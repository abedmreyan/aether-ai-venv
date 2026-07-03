FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 7950
CMD ["python", "main.py", "--transport", "sse", "--host", "0.0.0.0", "--port", "7950"]
