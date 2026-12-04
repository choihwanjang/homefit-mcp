FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir . && useradd --create-home --uid 10001 homefit
USER homefit
ENV HOMEFIT_HOST=0.0.0.0 HOMEFIT_PORT=8000 PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["homefit-mcp"]
