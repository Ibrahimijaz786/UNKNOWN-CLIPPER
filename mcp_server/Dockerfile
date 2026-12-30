FROM python:3.12-slim
WORKDIR /app
COPY mcp_server/requirements.txt ./mcp_server/requirements.txt
RUN pip install --no-cache-dir -r mcp_server/requirements.txt
COPY mcp_server ./mcp_server
ENV PYTHONUNBUFFERED=1
CMD ["python", "-m", "mcp_server.server"]
