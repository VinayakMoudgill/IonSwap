FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
# Tolerate slow networks: newer pip resumes broken downloads, and the cache mount
# keeps finished wheels across failed builds without adding them to the image.
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --timeout 120 --retries 10 --upgrade "pip>=25.2" && \
    pip install --timeout 120 --retries 10 --resume-retries 20 -r requirements.txt
COPY app ./app
COPY tests ./tests
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
