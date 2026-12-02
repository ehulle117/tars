# slim, not alpine: rawpy ships manylinux (glibc) wheels only
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py ./
COPY templates templates
ENV FILM_ROOT=/film
# Matches the owner of /mnt/user/pictures on Case, so files written over NFS look like the rest.
USER 1001:100
EXPOSE 8771
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8771"]
