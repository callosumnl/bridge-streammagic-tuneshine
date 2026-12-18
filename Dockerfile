FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY evo_tuneshine.py .
CMD ["python", "evo_tuneshine.py"]
