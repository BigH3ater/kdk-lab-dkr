FROM python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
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
