# Slim Python base + targeted TeX Live packages.
# ~1 GB image vs ~5 GB for texlive/texlive:latest. Builds in 2-3 min instead of 20+.
# Uses latexmk for multi-pass compilation; supports pdflatex / xelatex / lualatex.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    texlive-latex-base \
    texlive-latex-extra \
    texlive-latex-recommended \
    texlive-fonts-recommended \
    texlive-science \
    texlive-xetex \
    texlive-luatex \
    latexmk \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY python-common-lib ./python-common-lib
RUN pip install uv && uv sync

COPY app ./app

EXPOSE 9100
CMD ["uv", "run", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "9100"]