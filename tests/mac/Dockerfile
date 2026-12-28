# Stands in for a stock Mac: bash 3.2, no `timeout`, `flock` or `tac`, and BSD
# rules for `date`, `mktemp`, `stat`, `sed -i` and `realpath` (see bin/). It is
# quick and runs anywhere; the workflow runs the same tests on a real Mac too.
#
#   docker build -t agent-template-mac -f tests/mac/Dockerfile .
#   docker run --rm agent-template-mac
FROM bash:3.2

RUN apk add --no-cache git perl python3 openssh-client procps-ng tree \
    && rm -f /usr/bin/timeout /bin/timeout /usr/bin/flock /bin/flock /usr/bin/tac /usr/bin/nproc \
    && ln -sf /usr/local/bin/bash /bin/bash \
    && adduser -D -s /bin/bash tester

COPY tests/mac/bin /mac-bin
ENV PATH=/mac-bin:/usr/local/bin:/usr/bin:/bin

COPY --chown=tester:tester . /home/tester/template
USER tester
WORKDIR /home/tester/template
CMD ["bash", "tests/mac/run-tests.sh"]
