FROM python:3.13-alpine3.22
RUN apk add --no-cache tzdata && adduser -D -H -u 1870 koppelaar \
 && sed -i 's/^PRETTY_NAME=.*/PRETTY_NAME="Home Assistant (app)"/' /etc/os-release
WORKDIR /app
COPY hod_koppelaar.py ca.pem aanmelden.py start.py /app/
RUN chmod 755 /app && chmod 644 /app/*
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
ARG BUILD_VERSION BUILD_ARCH
LABEL io.hass.version="$BUILD_VERSION" io.hass.type="app" io.hass.arch="$BUILD_ARCH"
CMD ["python3", "/app/start.py"]
