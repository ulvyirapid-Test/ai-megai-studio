# Online version for Hugging Face Spaces (or any Docker host). Every visitor gets their own
# folder and uses their own API keys; files are deleted after 24 hours. See app.py PUBLIC_MODE.
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg fonts-noto-core fonts-khmeros \
 && rm -rf /var/lib/apt/lists/*

RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user PATH=/home/user/.local/bin:$PATH PUBLIC_MODE=1 PYTHONUNBUFFERED=1 PORT=7860
WORKDIR /home/user/app

COPY --chown=user requirements.txt .
RUN pip install --no-cache-dir --user -r requirements.txt

COPY --chown=user . .
EXPOSE 7860
CMD ["python", "app.py"]
