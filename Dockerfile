# Note that this ENV is the name of an argument/variable, not the Dockerfile ENV command
ARG ENV
ARG PYTHON_VERSION="3.11"
ARG USR_LOCAL_BIN=/usr/local/bin
ARG UV_VERSION="0.10.2"
ARG VENV_DIR=/app/.venv

FROM --platform=linux/amd64 ubuntu:noble AS build

ARG ENV
ARG PYTHON_VERSION
ARG USR_LOCAL_BIN
ARG UV_VERSION
ARG VENV_DIR

RUN apt-get -qy update && \
    apt-get install -qy --no-install-recommends --no-install-suggests \
      ca-certificates \
      curl \
      gcc \
      jq \
      libc-dev \
      libgeos-dev \
      libpq-dev \
      libffi-dev \
      make \
      openssh-client

# Set uv env variables for behavior and venv directory
ENV PATH=${USR_LOCAL_BIN}:${PATH} \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=${VENV_DIR} \
    UV_UNMANAGED_INSTALL=${USR_LOCAL_BIN}

# Create a virtual environment with uv inside the container
RUN curl -LsSf https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-installer.sh | sh && \
    uv venv ${VENV_DIR} --python ${PYTHON_VERSION} --seed

# Copy pyproject.toml and uv.lock to a temporary directory and install
# dependencies into the venv
COPY pyproject.toml /_lock/
COPY uv.lock /_lock/
RUN if [ "$ENV" = "dev" ] || [ "$ENV" = "test" ]; then \
        echo "Install all dependencies" && \
        cd /_lock && \
        uv sync --locked --no-install-project --all-groups; \
    else \
        echo "Install production dependencies only" && \
        cd /_lock && \
        uv sync --locked --no-install-project --no-group dev; \
    fi

# Start the runtime stage
FROM --platform=linux/amd64 ubuntu:noble

ARG ENV
ARG USR_LOCAL_BIN
ARG VENV_DIR

SHELL ["sh", "-exc"]

ENV DEV_PKGS="curl git postgresql-client lsb-release apt-transport-https ca-certificates gnupg"

RUN if [ "$ENV" = "dev" ] || [ "$ENV" = "test" ]; then \
        echo "Install terraform and dev dependencies" && \
        apt-get -qy update && \
        apt-get install -qy --no-install-recommends ${DEV_PKGS} && \
        curl -fsSL https://apt.releases.hashicorp.com/gpg | gpg --dearmor > /usr/share/keyrings/hashicorp-archive-keyring.gpg && \
        echo "deb [signed-by=/usr/share/keyrings/hashicorp-archive-keyring.gpg] https://apt.releases.hashicorp.com $(lsb_release -cs) main" > /etc/apt/sources.list.d/hashicorp.list && \
        apt-get update && \
        apt-get install -y --no-install-recommends terraform=0.13.3 && \
        apt-get clean && \
        rm -rf /var/lib/apt/lists && \
        rm -rf /var/cache/apt; \
    else \
        echo "Skipping terraform and dev dependencies"; \
        apt-get clean && \
        rm -rf /var/lib/apt/lists && \
        rm -rf /var/cache/apt; \
    fi

ENV PATH=${VENV_DIR}/bin:${USR_LOCAL_BIN}:${PATH}
ENV TZ=UTC
ENV VENV_DIR=${VENV_DIR}

RUN echo $TZ > /etc/timezone

RUN apt-get update -qy && \
    apt-get install -qyy \
        -o APT::Install-Recommends=false \
        -o APT::Install-Suggests=false \
        ca-certificates \
        expat \
        jq \
        postgresql-client && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists && \
    rm -rf /var/cache/apt

COPY wait_for_postgres.sh /usr/local/bin/wait_for_postgres.sh
RUN chmod 777 /usr/local/bin/wait_for_postgres.sh

# Copy the pre-built `/app` directory from the build stage
COPY --from=build /app /app
COPY app/settings/gunicorn_conf.py /app/gunicorn_conf.py
COPY app/settings/start.sh /app/start.sh
COPY newrelic.ini /app/newrelic.ini
RUN chmod -R 777 /app

COPY --from=build /root /root
RUN chmod -R 777 /root

COPY ./app /app/app

WORKDIR /app

ENTRYPOINT [ "/app/start.sh" ]
