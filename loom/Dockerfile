# The parts that run Loom: business data, with Loom's retail example in it, what agents know, and the
# team's documents. It holds none of loop's own code or secrets, and no real documents. See "Business
# data", "What an agent knows" and "Documents" in the README.
FROM python:3.13-slim-bookworm
# Loom 0.2.0 and what came right after it, its feed of changes:
# https://github.com/shinydrift/loom-ontology/blob/main/CHANGELOG.md. For a new version,
# change the number, the commit and the checksum, and requirements.txt if its needs changed.
ARG COMMIT=42db98db14e996fdaed7ec5165d10df5c768cee8
ADD --checksum=sha256:e118b99893db9c7896f594f8ba71b381ca25254187252050f1317c130b768f1c \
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
