FROM python:3.12-alpine
RUN pip install --no-cache-dir beautifulsoup4==4.12.3
COPY app /app
WORKDIR /app
CMD ["python", "-u", "/app/main.py"]
