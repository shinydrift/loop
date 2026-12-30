# The part that fetches packages for code in the sandbox. It holds nothing of loop. See server.py.
FROM python:3.13-slim-bookworm
COPY server.py /
# Not the user of the other parts.
RUN mkdir /run/packages && chown 1002:1002 /run/packages
USER 1002:1002
CMD ["python", "-I", "/server.py"]
