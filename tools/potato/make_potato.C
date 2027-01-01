// Assemble one POTATO-format ROOT file for a single module.
//
// The ph2_acf container has ROOT but no PyROOT, so the ROOT side of the POTATO
// builder is a macro. potato_builder.py gathers the measurements, writes them
// as plain CSV, and calls this.
//
// Layout follows a real GIPHT POTATO file:
//   Detector/, MonitorDQM/     Ph2_ACF content, this optical group only
//   Monitor/, MonitorHistory/  HV, LV and environment TGraphs on a time axis
//   IV/                        leakage current against bias, with RH and T
//   Info/, Summary/            TObjString metadata
//
// Times in the CSVs are already TDatime seconds (seconds since 1995-01-01),
// so no date parsing is needed here.

#include <fstream>
#include <sstream>
#include <string>
#include <vector>

#include "TDirectory.h"
#include "TFile.h"
#include "TGraph.h"
#include "TKey.h"
#include "TObjString.h"

namespace {

std::vector<std::vector<double>> readNumbers(const std::string& path, size_t columns)
{
    std::vector<std::vector<double>> rows;
    std::ifstream in(path.c_str());
    if(!in.good()) return rows;
    std::string line;
    while(std::getline(in, line))
    {
        if(line.empty()) continue;
        std::stringstream ss(line);
        std::vector<double> row;
        std::string cell;
        while(std::getline(ss, cell, ',')) row.push_back(atof(cell.c_str()));
        if(row.size() >= columns) rows.push_back(row);
    }
    return rows;
}

// key<TAB>value, one per line; the value may contain anything but a newline.
std::vector<std::pair<std::string, std::string>> readPairs(const std::string& path)
{
    std::vector<std::pair<std::string, std::string>> out;
    std::ifstream in(path.c_str());
    if(!in.good()) return out;
    std::string line;
    while(std::getline(in, line))
    {
        size_t tab = line.find('\t');
        if(tab == std::string::npos) continue;
        out.push_back(std::make_pair(line.substr(0, tab), line.substr(tab + 1)));
    }
    return out;
}

void writeGraph(TDirectory* dir, const char* name, const char* title,
                const std::vector<std::vector<double>>& rows, size_t xcol, size_t ycol,
                bool timeAxis)
{
    if(rows.empty()) return;
    TGraph g(rows.size());
    for(size_t i = 0; i < rows.size(); ++i) g.SetPoint(i, rows[i][xcol], rows[i][ycol]);
    g.SetName(name);
    g.SetTitle(title);
    if(timeAxis)
    {
        g.GetXaxis()->SetTimeDisplay(1);
        g.GetXaxis()->SetTimeFormat("%d/%m %H:%M%F1995-01-01 00:00:00");
    }
    dir->cd();
    g.Write(name);
}

// Copy a directory tree, dropping every optical group but the one kept.
void copyFiltered(TDirectory* src, TDirectory* dst, const std::string& keep)
{
    TList* keys = src->GetListOfKeys();
    std::vector<std::string> done;
    for(int i = 0; i < keys->GetSize(); ++i)
    {
        TKey*       key  = (TKey*)keys->At(i);
        std::string name = key->GetName();
        bool        seen = false;
        for(size_t j = 0; j < done.size(); ++j)
            if(done[j] == name) seen = true;
        if(seen) continue;
        done.push_back(name);

        if(name.compare(0, 12, "OpticalGroup") == 0 && name != keep) continue;

        TObject* obj = key->ReadObj();
        if(obj->InheritsFrom(TDirectory::Class()))
            copyFiltered((TDirectory*)obj, dst->mkdir(name.c_str()), keep);
        else
        {
            dst->cd();
            obj->Write(name.c_str());
        }
    }
}

} // namespace

void make_potato(const char* srcPath, const char* outPath, const char* keepOpticalGroup,
                 const char* csvDir)
{
    std::string dir(csvDir);

    TFile* src = TFile::Open(srcPath, "READ");
    if(!src || src->IsZombie())
    {
        printf("POTATO: cannot open source %s\n", srcPath);
        return;
    }
    // Refuse rather than write a module file with no module in it.
    TDirectory* board = (TDirectory*)src->Get("Detector/Board_0");
    if(!board || !board->GetKey(keepOpticalGroup))
    {
        printf("POTATO: %s is not in %s, nothing written\n", keepOpticalGroup, srcPath);
        src->Close();
        return;
    }

    TFile* out = TFile::Open(outPath, "RECREATE");

    const char* tops[2] = {"Detector", "MonitorDQM"};
    for(int i = 0; i < 2; ++i)
    {
        TDirectory* d = (TDirectory*)src->Get(tops[i]);
        if(d) copyFiltered(d, out->mkdir(tops[i]), std::string(keepOpticalGroup));
    }
    src->Close();

    std::vector<std::vector<double>> hv  = readNumbers(dir + "/hv.csv", 3);
    std::vector<std::vector<double>> lv  = readNumbers(dir + "/lv.csv", 3);
    std::vector<std::vector<double>> env = readNumbers(dir + "/env.csv", 4);
    std::vector<std::vector<double>> iv  = readNumbers(dir + "/iv.csv", 4);

    const char* monitorDirs[2] = {"Monitor", "MonitorHistory"};
    for(int i = 0; i < 2; ++i)
    {
        TDirectory* d = out->mkdir(monitorDirs[i]);
        writeGraph(d, "HV_Current", "HV current (uA)", hv, 0, 1, true);
        writeGraph(d, "HV_Voltage", "HV voltage (V)", hv, 0, 2, true);
        writeGraph(d, "LV_Current", "LV current (A)", lv, 0, 1, true);
        writeGraph(d, "LV_Voltage", "LV voltage (V)", lv, 0, 2, true);
        writeGraph(d, "ENV_Temperature", "Temperature (C)", env, 0, 1, true);
        writeGraph(d, "ENV_Humidity", "Relative humidity (%)", env, 0, 2, true);
        writeGraph(d, "ENV_Dewpoint", "Dew point (C)", env, 0, 3, true);
    }

    // POTATO reads SENSOR_TEMP_C and the lpGBT temperature out of the file
    // itself, from MonitorDQM, and not from the CSV the loader ingests. Our
    // monitoronly runs publish those over MQTT rather than writing them into
    // Results.root, so they are put back here under the exact names POTATO
    // looks for: verified against a GIPHT file as
    //   MonitorDQM/Detector/Board_0/OpticalGroup_n/
    //       D_B(0)_LpGBT_DQM_SensorTemp_OpticalGroup(n)   [TGraph]
    // The optical group number is part of the object's own name, so the real
    // group has to be used and not a running index.
    std::vector<std::vector<double>> sensor = readNumbers(dir + "/sensor.csv", 2);
    std::vector<std::vector<double>> lpgbt  = readNumbers(dir + "/lpgbt.csv", 2);
    if(!sensor.empty() || !lpgbt.empty())
    {
        std::string group(keepOpticalGroup);
        std::string number = group.substr(group.find('_') + 1);

        // Get-or-create at every level: a source that already carried
        // MonitorDQM has been copied above, ours has not.
        TDirectory* dqm = out->GetDirectory("MonitorDQM");
        if(!dqm) dqm = out->mkdir("MonitorDQM");
        TDirectory* det = dqm->GetDirectory("Detector");
        if(!det) det = dqm->mkdir("Detector");
        TDirectory* brd = det->GetDirectory("Board_0");
        if(!brd) brd = det->mkdir("Board_0");
        TDirectory* og = brd->GetDirectory(group.c_str());
        if(!og) og = brd->mkdir(group.c_str());

        std::string sensorName =
            "D_B(0)_LpGBT_DQM_SensorTemp_OpticalGroup(" + number + ")";
        std::string lpgbtName =
            "D_B(0)_LpGBT_DQM_LpGBTtemp_OpticalGroup(" + number + ")";
        writeGraph(og, sensorName.c_str(), "Sensor temperature (C)",
                   sensor, 0, 1, true);
        writeGraph(og, lpgbtName.c_str(), "lpGBT temperature (C)",
                   lpgbt, 0, 1, true);
    }

    if(!iv.empty())
    {
        TDirectory* d = out->mkdir("IV");
        writeGraph(d, "IV_Current", "Leakage current (nA) vs bias (V)", iv, 0, 1, false);
        writeGraph(d, "IV_Humidity", "Relative humidity (%) vs bias (V)", iv, 0, 2, false);
        writeGraph(d, "IV_Temperature", "Temperature (C) vs bias (V)", iv, 0, 3, false);
    }

    const char* metaFiles[2] = {"Info", "Summary"};
    for(int i = 0; i < 2; ++i)
    {
        std::vector<std::pair<std::string, std::string>> pairs =
            readPairs(dir + "/" + metaFiles[i] + ".csv");
        TDirectory* d = out->mkdir(metaFiles[i]);
        d->cd();
        for(size_t j = 0; j < pairs.size(); ++j)
        {
            TObjString s(pairs[j].second.c_str());
            s.Write(pairs[j].first.c_str());
        }
    }

    out->Close();
    printf("POTATO: wrote %s (HV %d, LV %d, ENV %d, IV %d points)\n", outPath, (int)hv.size(),
           (int)lv.size(), (int)env.size(), (int)iv.size());
}
