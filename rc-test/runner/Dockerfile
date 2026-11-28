# The rc-test runner: Python with Playwright/Chromium and the Docker CLI with Compose.
# The checks themselves are mounted from the checkout (/repo/rc-test), so editing them needs no rebuild.
FROM mcr.microsoft.com/playwright/python:v1.49.1-noble
COPY --from=docker:27-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker:27-cli /usr/local/libexec/docker/cli-plugins/ /usr/local/libexec/docker/cli-plugins/
RUN pip install --no-cache-dir --break-system-packages playwright==1.49.1
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /repo/rc-test
ENTRYPOINT ["python3", "-m", "rctest", "--repo", "/repo", "--out", "/out"]
