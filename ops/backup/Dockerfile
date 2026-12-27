FROM python:3.12.16-slim-trixie@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14
WORKDIR /backup
RUN test "$(dpkg --print-architecture)" = amd64 && test -s /etc/ssl/certs/ca-certificates.crt
ADD --checksum=sha256:a87ab5ba69a99bc6d8c95935ae467fa877daef50d11d9dabe0520ae01411f85c https://deb.debian.org/debian/pool/main/a/age/age_1.2.1-1+b5_amd64.deb /tmp/age.deb
ADD --checksum=sha256:53466b127f3f6e95c7a30352db7fcdd7b83d2143a03efbdcd005032b5047aa83 https://deb.debian.org/debian/pool/main/p/postgresql-17/postgresql-client-17_17.12-0+deb13u1_amd64.deb /tmp/postgresql-client-17.deb
ADD --checksum=sha256:b93ae6e06672919c28eb018e7e13af34f1a94fc357f21e28488d339faf53ec98 https://deb.debian.org/debian/pool/main/p/postgresql-17/libpq5_17.12-0+deb13u1_amd64.deb /tmp/libpq5.deb
RUN apt-get update && apt-get install -y --no-install-recommends /tmp/*.deb && rm -rf /var/lib/apt/lists/* /tmp/*.deb && \
    /usr/lib/postgresql/17/bin/pg_dump --version | grep -F ' 17.12 ' && \
    /usr/lib/postgresql/17/bin/psql --version | grep -F ' 17.12' && test "$(age --version)" = 1.2.1
COPY intevia/fly_database.py ops/backup/export.py ops/backup/recipient.txt ops/backup/removals_list.sql ./
RUN chmod 444 *.py recipient.txt removals_list.sql && python -IB export.py --check-recipient
USER 10001:10001
ENTRYPOINT ["python", "-IB", "/backup/export.py"]
