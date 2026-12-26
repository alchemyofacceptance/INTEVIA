FROM python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
RUN test -x /usr/bin/openssl && dpkg-query -W ca-certificates && test -s /etc/ssl/certs/ca-certificates.crt && python -c "import ssl, sys; sys.exit(sys.version_info[:3] != (3,12,16) or not ssl.create_default_context().get_ca_certs())"
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements-fly.txt requirements-postgresql.txt ./
RUN python -m pip install --disable-pip-version-check --no-cache-dir --require-hashes --only-binary=:all: -r requirements-fly.txt
COPY core/ core/
COPY intevia/ intevia/
COPY email_foundation/ email_foundation/
COPY src/ src/
COPY docs/library/ docs/library/
COPY docs/constitution/FREE_WILL_CHARTER.md docs/constitution/CARE_CONSTITUTIONAL_CHARTER.md docs/constitution/BOARD_MINIMUM_OF_THREE.json docs/constitution/
COPY manage.py ./
COPY ops/fly/collect.py /app/collect.py
RUN python collect.py && chmod -R a+rX /app
RUN python -m compileall -q core intevia email_foundation src && test -f intevia/__pycache__/fly_process.cpython-312.pyc
ENV DJANGO_SETTINGS_MODULE=intevia.fly_settings
USER 10001:10001
EXPOSE 8080
CMD ["python", "-m", "intevia.fly_process", "start"]
