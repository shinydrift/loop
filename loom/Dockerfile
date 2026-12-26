# The parts that run Loom: business data, with Loom's retail example in it, and what agents know. It
# holds none of loop's own code or secrets. See "Business data" and "What an agent knows" in the README.
FROM python:3.13-slim-bookworm
# Loom, https://github.com/shinydrift/loom-ontology. For a new version, change both, and
# requirements.txt if its needs changed.
ARG COMMIT=9323ba8f3a00121c6406b427440022b8ff265b05
ADD --checksum=sha256:64859cac38203126f39a6f90fe68b6ac53a91bf723302701458dc79d4688a426 \
    https://github.com/shinydrift/loom-ontology/archive/${COMMIT}.tar.gz /loom.tar.gz
RUN mkdir /loom && tar -xzf /loom.tar.gz -C /loom --strip-components 1 && rm /loom.tar.gz
COPY requirements.txt /
RUN pip install --no-cache-dir --require-hashes --only-binary :all: -r /requirements.txt
ENV PYTHONPATH=/loom/src PYTHONUNBUFFERED=1
COPY loom.yaml /loom/examples/retail/loom.yaml
RUN python /loom/examples/retail/seed.py
COPY knowledge /knowledge
COPY serve.py /
# The volume takes its owner from this folder.
RUN mkdir /data && chown 1002:1002 /data
# Not the user of the other parts.
USER 1002:1002
CMD ["python", "/serve.py", "/loom/examples/retail/ontology"]
