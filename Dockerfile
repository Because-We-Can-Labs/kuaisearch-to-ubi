FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY kuaisearch_to_ubi ./kuaisearch_to_ubi
RUN pip install --no-cache-dir ".[claude]" && useradd -m -u 1000 app
USER app
VOLUME ["/data"]
ENTRYPOINT ["kuaisearch-to-ubi"]
CMD ["all", "--data-dir", "/data/lite", "--out-dir", "/data/ubi"]
