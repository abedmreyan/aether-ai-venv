FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y curl && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Docker socket required: -v /var/run/docker.sock:/var/run/docker.sock
EXPOSE 7500

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "7500"]
