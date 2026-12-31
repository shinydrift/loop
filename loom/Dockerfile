# The parts that run Loom: business data, with Loom's retail example in it, what agents know, and the
# team's documents. It holds none of loop's own code or secrets, and no real documents. See "Business
# data", "What an agent knows" and "Documents" in the README.
FROM python:3.13-slim-bookworm
# Loom 0.2.0 and what came right after it, its feed of changes and who made them:
# https://github.com/shinydrift/loom-ontology/blob/main/CHANGELOG.md. For a new version,
# change the number, the commit and the checksum, and requirements.txt if its needs changed.
ARG COMMIT=8b4c96970264e6c60fba71c69933b65d7e78d74b
ADD --checksum=sha256:d3233f8d6c0ddbc688c6b3f72b0dbbbfe4746d2787224ffd0f19e45d7ebd2347 \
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
COPY serve.py load_documents.py upkeep.py /
# The volumes take their owner from these folders.
RUN mkdir /data /backups && chown 1002:1002 /data /backups
# Not the user of the other parts.
USER 1002:1002
CMD ["python", "/serve.py", "/loom/examples/retail/ontology"]
