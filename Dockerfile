FROM python:3.12-slim

WORKDIR /app

# 1️⃣ System deps (rarely changes)
RUN apt-get update && apt-get install -y gcc curl \
    && rm -rf /var/lib/apt/lists/*

# 2️⃣ Install uv (rarely changes)
RUN pip install uv

# 3️⃣ Copy dependency + source structure needed for build
COPY pyproject.toml .
COPY README.md .
COPY src ./src

# 4️⃣ Install dependencies (cached unless pyproject changes)
RUN uv pip install --system .

# 5️⃣ Copy rest of code (this changes frequently)
COPY . .

EXPOSE 8000

CMD ["uv", "run", "email-verifier"]