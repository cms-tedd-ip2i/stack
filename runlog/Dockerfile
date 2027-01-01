# Small, not based on ph2-acf-env: this is a bookkeeping service and has no
# business carrying the ~8 GB DAQ image around.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# uid/gid 1000 == daqtedd on mu03, so anything this writes stays
# host-editable. The Ph2_ACF container runs as root, which is how
# ph2_acf_persisted/Results/Run_* became root-owned; the results are mounted
# read-only here, so that does not matter to us.
RUN groupadd -g 1000 runlog && \
    useradd -u 1000 -g 1000 -m -s /bin/bash runlog

WORKDIR /opt/runlog
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

USER runlog
CMD ["python", "/opt/runlog/runlog.py"]
