# slim, not alpine: rawpy ships manylinux (glibc) wheels only
FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e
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
