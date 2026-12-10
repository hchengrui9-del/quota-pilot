# MCP server image (used by Glama's build/inspection and anyone who wants a container).
# Build: docker build -t quota-pilot .
# Run:   docker run -i quota-pilot
FROM python:3.12-slim

RUN pip install --no-cache-dir quota-pilot-cli==0.3.3

ENTRYPOINT ["quota-pilot", "mcp"]
