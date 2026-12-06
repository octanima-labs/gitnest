# Integration test image: real gitnest CLI against live GitHub releases on Ubuntu.
# Built by tests/integration/run.sh, which pipes the build context as a tar.
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl python3 python3-venv sudo \
    && rm -rf /var/lib/apt/lists/*

# Non-root tester with passwordless sudo: gitnest never runs sudo itself, the tests
# run the .deb handoff commands it prints, as a user would.
RUN useradd --create-home --shell /bin/bash tester \
    && echo "tester ALL=(ALL) NOPASSWD: ALL" > /etc/sudoers.d/tester \
    && chmod 0440 /etc/sudoers.d/tester \
    && echo 'APT::Get::Assume-Yes "true";' > /etc/apt/apt.conf.d/90assume-yes

# gitnest and the test runner share one venv outside HOME; pipx comes in as a gitnest dependency.
COPY pyproject.toml README.md LICENSE /src/
COPY src /src/src
RUN python3 -m venv /opt/gitnest \
    && /opt/gitnest/bin/pip install /src pytest pyyaml \
    && ln -s /opt/gitnest/bin/gitnest /usr/local/bin/gitnest

COPY tests/integration /tests/integration

USER tester
WORKDIR /home/tester
ENV SHELL=/bin/bash \
    GITNEST_INTEGRATION=1

ENTRYPOINT ["/opt/gitnest/bin/python", "-m", "pytest", "-p", "no:cacheprovider", "/tests/integration"]
CMD ["-v"]
