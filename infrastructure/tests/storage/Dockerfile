ARG GO
ARG PYTHON
FROM ${GO} AS build
ARG MINIO
ARG MC
ARG MINIO_SHA
ARG MC_SHA
RUN for app in minio mc; do \
    if [ "$app" = minio ]; then tag=$MINIO; hash=$MINIO_SHA; else tag=$MC; hash=$MC_SHA; fi; \
    curl -fsSL --retry 3 https://codeload.github.com/minio/$app/tar.gz/refs/tags/$tag -o src.tgz && \
    echo "$hash  src.tgz" | sha256sum -c - && mkdir "$app" && tar -xf src.tgz --strip-components=1 -C "$app" && \
    (cd "$app" && CGO_ENABLED=0 go build -mod=readonly -trimpath -ldflags="-s -w" -o /out/$app . && go mod verify) || exit 1; done
FROM ${PYTHON} AS client
COPY requirements.txt /
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements.txt
COPY . /suite
USER 65532
FROM client AS storage
COPY --from=build /out/ /usr/local/bin/
