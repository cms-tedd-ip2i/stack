# Small, not based on ph2-acf-env: this is a bookkeeping service and has no
# business carrying the ~8 GB DAQ image around. Same reasoning as runlog.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# uid/gid 1000 == daqtedd on mu03, so anything this writes stays host-editable.
RUN groupadd -g 1000 cmsdb && \
    useradd -u 1000 -g 1000 -m -s /bin/bash cmsdb

WORKDIR /opt/cmsdb
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

USER cmsdb
CMD ["python", "-m", "cmsdb.service"]
