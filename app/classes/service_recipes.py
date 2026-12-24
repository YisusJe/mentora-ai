"""Closed service recipes built and started by the app without allowing arbitrary commands in YAML."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

_ARCH_MAP = {
    "x86_64": "x86_64",
    "amd64": "x86_64",
    "aarch64": "aarch64",
    "arm64": "aarch64",
}

_AWS_RPM_URL = "https://downloads.aws.com/aws-emulator/packages/aws-emulator/LTS/latest/aws-emulator-{arch}.rpm"


def normalize_arch(raw: str) -> str:
    """Normalize the Docker daemon architecture to `x86_64` or `aarch64`, or raise `ValueError`."""
    key = raw.strip().lower() if isinstance(raw, str) else ""
    if key not in _ARCH_MAP:
        raise ValueError(f"Arquitectura no compatible con las recetas de servicio: {raw!r}.")
    return _ARCH_MAP[key]


def aws_emulator_dockerfile(arch: str) -> str:
    """Minimal official AWS Emulator Dockerfile with `/home/emulator/.aws` set up for UID 1000."""
    rpm_url = _AWS_RPM_URL.format(arch=normalize_arch(arch))
    return (
        "FROM public.ecr.aws/amazonlinux/amazonlinux:2023-minimal\n"
        f"ADD {rpm_url} /tmp/aws-emulator.rpm\n"
        "RUN rpm -i /tmp/aws-emulator.rpm && rm /tmp/aws-emulator.rpm \\\n"
        "    && mkdir -p /home/emulator/.aws && chown -R 1000:1000 /home/emulator\n"
        "USER 1000\n"
        "ENV HOME=/home/emulator EMULATOR_BIND_ADDRESS=0.0.0.0\n"
        'ENTRYPOINT ["aws-emulator"]\n'
    )


@dataclass(frozen=True)
class ServiceRecipe:
    """Trusted, self-contained recipe for building and connecting a class service."""

    id: str
    dockerfile_fn: Callable[[str], str]
    command: tuple[str, ...]
    config_dir: str
    client_mount: str
    share_network: bool
    client_env: tuple[tuple[str, str], ...]
    compose_healthcheck: dict
    health_url: str
    route_summary: str
    preparer_hint: str

    def dockerfile(self, arch: str) -> str:
        return self.dockerfile_fn(arch)


_AWS_EMULATOR = ServiceRecipe(
    id="aws-emulator",
    dockerfile_fn=aws_emulator_dockerfile,
    command=("-t", "off"),
    config_dir="/home/emulator/.aws",
    client_mount="/home/node/.aws",
    share_network=True,
    client_env=(
        ("HOME", "/home/node"),
        ("AWS_ENDPOINT_URL", "https://127.0.0.1:9297"),
        ("AWS_SHARED_CREDENTIALS_FILE", "/home/node/.aws/emulator/9297/emulator_credentials"),
        ("AWS_CONFIG_FILE", "/home/node/.aws/emulator/9297/config"),
        ("AWS_CA_BUNDLE", "/home/node/.aws/emulator/9297/ca.pem"),
        ("NODE_EXTRA_CA_CERTS", "/home/node/.aws/emulator/9297/ca.pem"),
        ("AWS_EC2_METADATA_DISABLED", "true"),
        ("AWS_DISABLE_HOST_PREFIX_INJECTION", "true"),
        ("AWS_REGION", "us-east-1"),
    ),
    compose_healthcheck={
        "test": [
            "CMD",
            "sh",
            "-c",
            "test -s /home/emulator/.aws/emulator/9297/ca.pem "
            "&& test -s /home/emulator/.aws/emulator/9297/emulator_credentials",
        ],
        "interval": "1s",
        "timeout": "2s",
        "retries": 20,
        "start_period": "1s",
    },
    health_url="https://127.0.0.1:9297/__admin/health",
    route_summary=(
        "local AWS Emulator supporting S3, SQS, SNS, DynamoDB, Lambda, EventBridge, "
        "Secrets Manager, KMS, and Step Functions (no real IAM policy enforcement, no VPC/networking, "
        "no web console, no multi-region)"
    ),
    preparer_hint=(
        "AWS Emulator is preconfigured via environment variables at https://127.0.0.1:9297 with "
        "NODE_EXTRA_CA_CERTS pointing to its CA cert in /home/node/.aws; instantiate @aws-sdk/* "
        "clients with default config (e.g. `new S3Client({})`) without hardcoding endpoints or "
        "disabling TLS, and use localhost if connecting to dynamic resource ports"
    ),
)

SERVICE_RECIPES: dict[str, ServiceRecipe] = {_AWS_EMULATOR.id: _AWS_EMULATOR}


def get_recipe(name: str) -> ServiceRecipe:
    """Return the registered recipe by id, or raise `ValueError`."""
    if not isinstance(name, str) or name not in SERVICE_RECIPES:
        raise ValueError(f"Receta de servicio desconocida: {name!r}.")
    return SERVICE_RECIPES[name]
