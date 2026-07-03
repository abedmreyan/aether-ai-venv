FROM ubuntu:22.04

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONUNBUFFERED=1
ENV AGENT_WORKSPACE=/workspace
ENV AGENT_VAULT=/vault
ENV AGENT_BROWSER_DIR=/browser-profile

# System dependencies
RUN apt-get update && apt-get install -y \
    python3.11 python3-pip python3.11-venv \
    curl wget git \
    && rm -rf /var/lib/apt/lists/*

# Set python3.11 as default
RUN update-alternatives --install /usr/bin/python3 python3 /usr/bin/python3.11 1 \
    && update-alternatives --install /usr/bin/python python /usr/bin/python3.11 1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Install Playwright + Chromium
RUN playwright install chromium --with-deps

COPY . .

# Persistent volume mount points
VOLUME ["/workspace", "/vault", "/browser-profile", "/logs"]

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
