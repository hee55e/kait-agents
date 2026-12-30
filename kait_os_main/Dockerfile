# KAIT OS - Runtime Dockerfile
FROM python:3.11-slim

# The build context is the package directory itself. Keep its contents under
# /app/kait_os_main and expose the parent so canonical kait_os_main.* imports
# resolve without loading the same module under a second top-level identity.
WORKDIR /app/kait_os_main
ENV PYTHONPATH=/app

# System dependencies
RUN apt-get update && apt-get install -y \
    build-essential \
    libpq-dev \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Install watchfiles for worker auto-reload
RUN pip install --no-cache-dir watchfiles

# Copy requirements first (cache layers).
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# The production Compose fleet enables the memory worker, so its separately
# pinned dependency is part of this image without invalidating the core layer.
COPY requirements-memory.txt .
RUN pip install --no-cache-dir -r requirements-memory.txt

# Copy application code
COPY . .

# Default command (overridden in docker-compose) follows the canonical profile router.
CMD ["python", "-m", "kait_os_main.run", "--profile", "server", "--host", "0.0.0.0", "--port", "8000"]
