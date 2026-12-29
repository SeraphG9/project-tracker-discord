FROM python:3.12-slim
WORKDIR /app
COPY backend/ backend/
COPY frontend/ frontend/
ENV PORT=8765 HOST=0.0.0.0 DATA_DIR=/data
VOLUME ["/data"]
EXPOSE 8765
# Put a TLS reverse proxy in front for production use.
CMD ["python3", "backend/app.py"]
