# Small, not based on ph2-acf-env: this is a bookkeeping service and has no
# business carrying the ~8 GB DAQ image around. Same reasoning as runlog.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# uid/gid 1000 == daqtedd on mu03, so anything this writes stays host-editable.
RUN groupadd -g 1000 cmsdb && \
    useradd -u 1000 -g 1000 -m -s /bin/bash cmsdb

# /opt, not /opt/cmsdb: the code is mounted at /opt/cmsdb as a package, so
# `python -m cmsdb.service` only resolves from its parent.
WORKDIR /opt
COPY requirements.txt /opt/cmsdb/requirements.txt
RUN pip install --no-cache-dir -r /opt/cmsdb/requirements.txt

USER cmsdb
CMD ["python", "-m", "cmsdb.service"]
