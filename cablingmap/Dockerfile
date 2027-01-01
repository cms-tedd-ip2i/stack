# Config generator for the TEDD cold-test stack.
#
# Deliberately NOT based on ph2-acf-env: this is a small, run-on-demand Python
# tool that must be buildable and runnable without touching the ~8 GB Ph2_ACF
# image or the running ph2acf-ph2_acf-1 container.
#
# The image carries only the interpreter and the dependencies. The generator
# script, its config and the templates are bind-mounted from the repo so an
# operator can edit them and re-run without a rebuild.
FROM python:3.11-slim

# uid/gid 1000 == daqtedd on lyocmsmu03, so files written into the staging
# directory are owned by the host user and stay editable. This is the whole
# reason the generator does not run as root: the Ph2_ACF container does, which
# is how ph2_acf_persisted/Results/Run_* ended up root-owned and unwritable.
RUN groupadd -g 1000 generator \
 && useradd -u 1000 -g 1000 -m -s /bin/bash generator

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt \
 && rm -f /tmp/requirements.txt

# Keeps Python from trying to drop __pycache__ into the read-only mounts.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CABLINGMAP_SRC=/opt/cablingmap

WORKDIR /work
USER 1000:1000

ENTRYPOINT ["python", "/opt/cablingmap-gen/generate_configs.py"]
CMD ["--help"]
