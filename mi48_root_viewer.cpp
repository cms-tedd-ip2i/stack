#include <TApplication.h>
#include <TCanvas.h>
#include <TFile.h>
#include <TH2D.h>
#include <TROOT.h>
#include <TSystem.h>

#include <mosquitto.h>
#include <nlohmann/json.hpp>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstdint>
#include <exception>
#include <iostream>
#include <limits>
#include <memory>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

namespace {

using json = nlohmann::json;
volatile std::sig_atomic_t keepRunning = 1;

void handleSignal(int)
{
    keepRunning = 0;
}

class MosquittoLibrary {
public:
    MosquittoLibrary()
    {
        const int result = mosquitto_lib_init();
        if (result != MOSQ_ERR_SUCCESS)
            throw std::runtime_error(mosquitto_strerror(result));
    }

    ~MosquittoLibrary()
    {
        mosquitto_lib_cleanup();
    }

    MosquittoLibrary(const MosquittoLibrary&) = delete;
    MosquittoLibrary& operator=(const MosquittoLibrary&) = delete;
};

struct FrameAccumulator {
    std::unique_ptr<TH2D> histogram;
    std::vector<double> means;
    std::vector<std::uint64_t> counts;
    std::size_t rows = 0;
    std::size_t columns = 0;
    std::uint64_t frameCount = 0;

    void reset()
    {
        std::fill(means.begin(), means.end(), 0.0);
        std::fill(counts.begin(), counts.end(), 0);
        if (histogram) {
            histogram->Reset();
        }
    }

    void addFrame(const json& payload)
    {
        if (!payload.is_object() || !payload.contains("shape") ||
            !payload.contains("data") || !payload["shape"].is_array() ||
            !payload["data"].is_array()) {
            throw std::runtime_error("payload must contain array fields 'shape' and 'data'");
        }

        const auto& shape = payload["shape"];
        if (shape.size() != 2 || !shape[0].is_number_integer() ||
            !shape[1].is_number_integer()) {
            throw std::runtime_error("'shape' must contain two integer dimensions");
        }

        const auto rowValue = shape[0].get<long long>();
        const auto columnValue = shape[1].get<long long>();
        if (rowValue <= 0 || columnValue <= 0) {
            throw std::runtime_error("frame dimensions must be positive");
        }

        const auto frameRows = static_cast<std::size_t>(rowValue);
        const auto frameColumns = static_cast<std::size_t>(columnValue);
        if (frameRows > static_cast<std::size_t>(std::numeric_limits<int>::max()) ||
            frameColumns > static_cast<std::size_t>(std::numeric_limits<int>::max())) {
            throw std::runtime_error("frame dimensions exceed ROOT histogram limits");
        }
        if (frameRows > std::numeric_limits<std::size_t>::max() / frameColumns) {
            throw std::runtime_error("frame dimensions are too large");
        }
        const std::size_t pixelCount = frameRows * frameColumns;
        const auto& data = payload["data"];

        std::vector<double> values;
        values.reserve(pixelCount);
        const auto appendPixel = [&values](const json& pixel) {
            if (!pixel.is_number()) {
                throw std::runtime_error("'data' contains a non-numeric pixel");
            }
            const double value = pixel.get<double>();
            if (!std::isfinite(value)) {
                throw std::runtime_error("'data' contains a non-finite pixel");
            }
            values.push_back(value);
        };

        if (data.size() == pixelCount &&
            (data.empty() || !data.front().is_array())) {
            for (const auto& pixel : data) {
                appendPixel(pixel);
            }
        } else if (data.size() == frameRows) {
            for (const auto& row : data) {
                if (!row.is_array() || row.size() != frameColumns) {
                    throw std::runtime_error("'data' rows do not match 'shape'");
                }
                for (const auto& pixel : row) {
                    appendPixel(pixel);
                }
            }
        } else {
            throw std::runtime_error("'data' size does not match 'shape'");
        }

        if (!histogram) {
            rows = frameRows;
            columns = frameColumns;
            means.assign(pixelCount, 0.0);
            counts.assign(pixelCount, 0);
            histogram = std::make_unique<TH2D>(
                "temperature_mean",
                "MI48 cumulative mean temperature;Pixel column;Pixel row",
                static_cast<int>(columns), 0.0, static_cast<double>(columns),
                static_cast<int>(rows), 0.0, static_cast<double>(rows));
            histogram->SetDirectory(nullptr);
            histogram->SetStats(false);
        } else if (frameRows != rows || frameColumns != columns) {
            throw std::runtime_error("frame dimensions changed after the first frame");
        }

        if (frameCount == std::numeric_limits<std::uint64_t>::max()) {
            throw std::runtime_error("frame counter overflow");
        }

        for (std::size_t index = 0; index < pixelCount; ++index) {
            if (counts[index] == std::numeric_limits<std::uint64_t>::max()) {
                throw std::runtime_error("pixel sample counter overflow");
            }

            ++counts[index];
            means[index] += (values[index] - means[index]) /
                            static_cast<double>(counts[index]);
            const int xBin = static_cast<int>(index % columns) + 1;
            const int yBin = static_cast<int>(index / columns) + 1;
            histogram->SetBinContent(xBin, yBin, means[index]);
        }
        ++frameCount;
    }
};

void onMessage(struct mosquitto*, void* context,
               const struct mosquitto_message* message)
{
    auto& accumulator = *static_cast<FrameAccumulator*>(context);
    if (!message || !message->payload || message->payloadlen <= 0) {
        std::cerr << "MQTT: received an empty message\n";
        return;
    }

    try {
        const auto* payload = static_cast<const char*>(message->payload);
        const json frame = json::parse(payload, payload + message->payloadlen);
        accumulator.addFrame(frame);
    } catch (const std::exception& error) {
        std::cerr << "MQTT frame rejected: " << error.what() << '\n';
    }
}

void saveHistogram(const FrameAccumulator& accumulator,
                   const std::string& outputPath)
{
    if (!accumulator.histogram) {
        throw std::runtime_error("no valid MQTT frame was received; ROOT file not created");
    }

    TFile output(outputPath.c_str(), "RECREATE");
    if (output.IsZombie()) {
        throw std::runtime_error("cannot create ROOT file: " + outputPath);
    }
    if (accumulator.histogram->Write() <= 0) {
        throw std::runtime_error("failed to write histogram to ROOT file: " +
                                 outputPath);
    }
    output.Close();
    std::cout << "Saved " << outputPath << " (" << accumulator.frameCount
              << " frames)\n";
}

} // namespace

int main(int argc, char** argv)
{
    std::vector<std::string> positionalArguments;
    double refreshSeconds = 0.0;
    for (int index = 1; index < argc; ++index) {
        const std::string argument = argv[index];
        if (argument == "--refresh") {
            if (index + 1 >= argc) {
                std::cerr << "Invalid --refresh value: expected seconds\n";
                return 2;
            }
            try {
                std::size_t parsedLength = 0;
                refreshSeconds = std::stod(argv[++index], &parsedLength);
                if (parsedLength != std::string(argv[index]).size() ||
                    !std::isfinite(refreshSeconds) || refreshSeconds < 0.0) {
                    throw std::invalid_argument(
                        "seconds must be a non-negative number");
                }
            } catch (const std::exception& error) {
                std::cerr << "Invalid --refresh value: " << error.what() << '\n';
                return 2;
            }
        } else if (argument.rfind("--", 0) == 0) {
            std::cerr << "Unknown option: " << argument << '\n';
            return 2;
        } else {
            positionalArguments.push_back(argument);
        }
    }

    if (positionalArguments.size() > 4) {
        std::cerr << "Usage: " << argv[0]
                  << " [--refresh seconds] [broker [port [topic [output.root]]]]\n";
        return 2;
    }

    const std::string broker =
        positionalArguments.size() > 0 ? positionalArguments[0] : "localhost";
    int port = 1883;
    if (positionalArguments.size() > 1) {
        try {
            std::size_t parsedLength = 0;
            const long parsedPort =
                std::stol(positionalArguments[1], &parsedLength);
            if (parsedLength != positionalArguments[1].size() ||
                parsedPort <= 0 || parsedPort > 65535) {
                throw std::invalid_argument("port must be an integer from 1 to 65535");
            }
            port = static_cast<int>(parsedPort);
        } catch (const std::exception& error) {
            std::cerr << "Invalid MQTT port: " << error.what() << '\n';
            return 2;
        }
    }
    const std::string topic =
        positionalArguments.size() > 2 ? positionalArguments[2]
                                        : "mi48/cms_dee/raw";
    const std::string outputPath =
        positionalArguments.size() > 3 ? positionalArguments[3]
                                        : "mi48_temperature_mean.root";

    int rootArgc = 1;
    char* rootArgv[] = {argv[0], nullptr};
    TApplication application("mi48_root_viewer", &rootArgc, rootArgv);
    gROOT->SetBatch(false);

    try {
        MosquittoLibrary mosquittoLibrary;
        std::unique_ptr<mosquitto, decltype(&mosquitto_destroy)> client(
            mosquitto_new("mi48_root_viewer", true, nullptr), mosquitto_destroy);
        if (!client) {
            throw std::runtime_error("cannot create MQTT client");
        }

        FrameAccumulator accumulator;
        mosquitto_message_callback_set(client.get(), onMessage);
        mosquitto_user_data_set(client.get(), &accumulator);

        int result = mosquitto_connect(client.get(), broker.c_str(), port, 60);
        if (result != MOSQ_ERR_SUCCESS) {
            throw std::runtime_error("MQTT connection failed: " +
                                     std::string(mosquitto_strerror(result)));
        }
        result = mosquitto_subscribe(client.get(), nullptr, topic.c_str(), 0);
        if (result != MOSQ_ERR_SUCCESS) {
            throw std::runtime_error("MQTT subscribe failed: " +
                                     std::string(mosquitto_strerror(result)));
        }

        std::signal(SIGINT, handleSignal);
        std::signal(SIGTERM, handleSignal);
        std::cout << "Listening on " << broker << ':' << port << " topic "
                  << topic << ". Press Ctrl+C to save and exit.\n";

        std::unique_ptr<TCanvas> canvas;
        std::uint64_t displayedFrames = 0;
        const auto refreshInterval =
            std::chrono::duration<double>(refreshSeconds);
        auto nextRefresh = std::chrono::steady_clock::now() + refreshInterval;
        while (keepRunning) {
            result = mosquitto_loop(client.get(), 100, 1);
            if (result != MOSQ_ERR_SUCCESS) {
                throw std::runtime_error("MQTT loop failed: " +
                                         std::string(mosquitto_strerror(result)));
            }

            const auto now = std::chrono::steady_clock::now();
            if (refreshSeconds > 0.0 && now >= nextRefresh) {
                accumulator.reset();
                nextRefresh = now + refreshInterval;
                std::cout << "Histogram reset after " << refreshSeconds
                          << " seconds\n";
                if (canvas) {
                    canvas->Modified();
                    canvas->Update();
                }
            }

            if (accumulator.histogram &&
                accumulator.frameCount != displayedFrames) {
                if (!canvas) {
                    canvas = std::make_unique<TCanvas>(
                        "mi48_temperature",
                        "MI48 cumulative mean temperature", 900, 700);
                    accumulator.histogram->Draw("COLZ");
                }
                canvas->Modified();
                canvas->Update();
                displayedFrames = accumulator.frameCount;
            }

            gSystem->ProcessEvents();
            std::this_thread::sleep_for(std::chrono::milliseconds(5));
        }

        mosquitto_disconnect(client.get());
        saveHistogram(accumulator, outputPath);
    } catch (const std::exception& error) {
        std::cerr << "mi48_root_viewer: " << error.what() << '\n';
        return 1;
    }

    return 0;
}
