FROM python:3.12-slim

WORKDIR /app

# Install lightweight cloud dependencies
COPY requirements-cloud.txt .
RUN pip install --no-cache-dir -r requirements-cloud.txt

# Copy project source and archive database
COPY . .

ENV USE_CHROMADB=false
ENV PORT=8000

EXPOSE 8000

CMD ["sh", "-c", "uvicorn src.web.app:app --host 0.0.0.0 --port ${PORT:-8000}"]
