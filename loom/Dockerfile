# The parts that run Loom: business data, with Loom's retail example in it, what agents know, and the
# team's documents. It holds none of loop's own code or secrets, and no real documents. See "Business
# data", "What an agent knows" and "Documents" in the README.
FROM python:3.13-slim-bookworm
# Loom, https://github.com/shinydrift/loom-ontology. For a new version, change both, and
# requirements.txt if its needs changed.
ARG COMMIT=d990f80cb7119ef01377ceeed7d9a0a623baafc6
ADD --checksum=sha256:9eeaa3af8b9d902cbb1f037099c135deca549c422c6693b41e7ee15b38facd4b \
    https://github.com/shinydrift/loom-ontology/archive/${COMMIT}.tar.gz /loom.tar.gz
RUN mkdir /loom && tar -xzf /loom.tar.gz -C /loom --strip-components 1 && rm /loom.tar.gz
COPY requirements.txt /
RUN pip install --no-cache-dir --require-hashes --only-binary :all: -r /requirements.txt
ENV PYTHONPATH=/loom/src PYTHONUNBUFFERED=1
COPY loom.yaml /loom/examples/retail/loom.yaml
COPY retail /loom/examples/retail/ontology/actions
# Its two actions that delete something for good are left out. The data goes into a volume, which
# takes its first content and its owner from here.
RUN cd /loom/examples/retail && rm ontology/actions/delete-ticket.yaml \
    ontology/actions/forget-customer.yaml && python seed.py && chown -R 1002:1002 .warehouse
COPY knowledge /knowledge
COPY documents /documents
COPY serve.py load_documents.py /
# The volume takes its owner from this folder.
RUN mkdir /data && chown 1002:1002 /data
# Not the user of the other parts.
USER 1002:1002
CMD ["python", "/serve.py", "/loom/examples/retail/ontology"]
