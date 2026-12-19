FROM python:3.12.16-slim@sha256:83a3d520b9b3bb2e3e81f8fec33f263e4f51c64f08673e16aba0830a2d4a5a4b
# house-planner api: stdlib-only Python (http.server + sqlite3), so there is no
# requirements.txt. Same base pin as stacks/dashboard/mealplan (Renovate tracks it).
RUN install -d -o 1000 -g 1000 /data
WORKDIR /app
COPY app.py catalog.json /app/
# The rootfs is read-only (compose read_only), so no __pycache__ writes.
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 1000:1000
EXPOSE 8080
CMD ["python", "/app/app.py"]
