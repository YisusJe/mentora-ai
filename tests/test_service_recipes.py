import pytest

from app.classes.service_recipes import SERVICE_RECIPES, aws_emulator_dockerfile, get_recipe, normalize_arch


def test_normalize_arch_maps_x86_and_arm_and_rejects_unknown():
    assert normalize_arch("x86_64") == "x86_64"
    assert normalize_arch("amd64") == "x86_64"
    assert normalize_arch("aarch64") == "aarch64"
    assert normalize_arch("arm64") == "aarch64"
    with pytest.raises(ValueError):
        normalize_arch("s390x")


def test_aws_emulator_dockerfile_uses_official_rpm_and_uid_1000_aws_dir():
    df = aws_emulator_dockerfile("x86_64")
    assert "FROM public.ecr.aws/amazonlinux/amazonlinux:2023-minimal" in df
    assert "https://downloads.aws.com/aws-emulator/packages/aws-emulator/LTS/latest/aws-emulator-x86_64.rpm" in df
    assert "mkdir -p /home/emulator/.aws && chown -R 1000:1000 /home/emulator" in df
    assert "USER 1000" in df
    assert "EMULATOR_BIND_ADDRESS=0.0.0.0" in df
    assert 'ENTRYPOINT ["aws-emulator"]' in df
    assert "aws-emulator-aarch64.rpm" in aws_emulator_dockerfile("arm64")


def test_aws_emulator_recipe_contract_and_lookup():
    recipe = get_recipe("aws-emulator")
    assert SERVICE_RECIPES["aws-emulator"] is recipe
    assert recipe.command == ("-t", "off")
    assert recipe.share_network is True
    assert recipe.config_dir == "/home/emulator/.aws"
    assert recipe.client_mount == "/home/node/.aws"
    assert recipe.health_url == "https://127.0.0.1:9297/__admin/health"
    env_dict = dict(recipe.client_env)
    assert env_dict == {
        "HOME": "/home/node",
        "AWS_ENDPOINT_URL": "https://127.0.0.1:9297",
        "AWS_SHARED_CREDENTIALS_FILE": "/home/node/.aws/emulator/9297/emulator_credentials",
        "AWS_CONFIG_FILE": "/home/node/.aws/emulator/9297/config",
        "AWS_CA_BUNDLE": "/home/node/.aws/emulator/9297/ca.pem",
        "NODE_EXTRA_CA_CERTS": "/home/node/.aws/emulator/9297/ca.pem",
        "AWS_EC2_METADATA_DISABLED": "true",
        "AWS_DISABLE_HOST_PREFIX_INJECTION": "true",
        "AWS_REGION": "us-east-1",
    }
    assert "NODE_TLS_REJECT_UNAUTHORIZED" not in env_dict
    assert recipe.compose_healthcheck["test"][0] == "CMD"
    assert "IAM" in recipe.route_summary
    assert "S3" in recipe.route_summary and "DynamoDB" in recipe.route_summary
    assert "https://127.0.0.1:9297" in recipe.preparer_hint
    with pytest.raises(ValueError):
        get_recipe("unknown-recipe")
