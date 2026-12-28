# Backs up loop's database. See "Backups" in the README. It has to be the same Postgres as in
# compose.yaml, as an older pg_dump refuses to copy a newer database.
FROM postgres:16
COPY backup.sh check.sh /
# The volume takes its owner from this folder.
RUN mkdir /backups && chown postgres:postgres /backups && chmod 700 /backups
USER postgres
# Without Postgres's own start script, which would set up a database here.
ENTRYPOINT []
CMD ["bash", "/backup.sh"]
