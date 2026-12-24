#!/bin/sh
set -eu

python manage.py migrate --noinput

if [ "${HORREUM_ENABLE_SCHEDULER:-true}" = "true" ]; then
  (
    sleep 30
    while true; do
      python manage.py send_expiry_alerts || true
      sleep "${HORREUM_ALERT_CHECK_INTERVAL:-900}"
    done
  ) &
fi

exec gunicorn horreum.wsgi:application \
  --bind "0.0.0.0:${PORT:-8000}" \
  --workers "${GUNICORN_WORKERS:-2}" \
  --threads "${GUNICORN_THREADS:-4}" \
  --access-logfile - \
  --error-logfile -
