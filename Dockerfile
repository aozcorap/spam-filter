FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY spamfilter ./spamfilter
RUN useradd -r -u 10001 spam && mkdir /data && chown spam /data
USER spam
ENV DATA_DIR=/data
CMD ["python", "-m", "spamfilter", "run"]
