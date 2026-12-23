# The dandi-validation image, following the convention of dandi/dandi-archive#2987:
#
# - Its environment is pixi.lock, resolved from pixi.toml. The lock pins the six validator
#   packages, Python, git, git-annex, DataLad, datalad-container and con-duct, with checksums.
# - Two stages: the official pixi image installs the locked environment, and a plain Ubuntu
#   receives only that environment, its lock and an activation script. Both are pinned by digest.
# - It holds the operation of every capsule, the `dandi-validation` command, beside the environment.
# - It is published as ghcr.io/dandi-validations/dandi-validation:<version code>, where the
#   version code is derived from the six validator versions it contains and the version of that
#   command (see .github/workflows/build_container.yml and src/dandi_validations/_version_code.py).
#
# The environment lives at the same path in both stages, since conda environments are not
# relocatable.

FROM ghcr.io/prefix-dev/pixi:0.87.0-noble@sha256:956c5b3640095935cec2f98e61decd53d2609dadda284e02b8d298e4ab53d4ab AS build

# Fetching the PyPI packages pinned to git commits needs git. pixi installs the conda packages,
# the locked git among them, before the PyPI ones, so the environment's own git does it: no
# operating-system package (or mirror) is involved.
ENV PATH=/opt/dandi-validation/.pixi/envs/default/bin:${PATH}

WORKDIR /opt/dandi-validation
COPY pixi.toml pixi.lock ./
RUN pixi install --locked \
    && pixi shell-hook --shell bash > activate.sh


FROM ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd

LABEL org.opencontainers.image.source="https://github.com/dandi-validations/dandi-validations"
LABEL org.opencontainers.image.description="dandi validate, streaming (dandi/dandi-cli#1956), with DataLad, datalad-container and con-duct; tagged by validator version code (dandi/dandi-archive#2987)."
LABEL org.opencontainers.image.licenses="MIT"

COPY --from=build /opt/dandi-validation/.pixi/envs/default /opt/dandi-validation/.pixi/envs/default
COPY --from=build /opt/dandi-validation/pixi.toml /opt/dandi-validation/pixi.lock /opt/dandi-validation/activate.sh /opt/dandi-validation/
COPY dandi-validation dandi-validation-versions /usr/local/bin/

# What activate.sh sets, as image environment, so that `apptainer exec` (which sources nothing)
# finds the environment too.
ENV CONDA_PREFIX=/opt/dandi-validation/.pixi/envs/default \
    PATH=/opt/dandi-validation/.pixi/envs/default/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    DANDI_NO_ET=1

RUN chmod 0755 /usr/local/bin/dandi-validation /usr/local/bin/dandi-validation-versions \
    && dandi-validation --version \
    && dandi-validation-versions > /opt/dandi-validation/versions.json \
    && cat /opt/dandi-validation/versions.json \
    && git annex version --raw \
    && echo \
    && datalad containers-list --help > /dev/null \
    && duct --version \
    && dandi --version

CMD ["dandi-validation-versions"]
