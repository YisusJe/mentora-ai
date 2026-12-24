import pytest

from app.coach.technologies import TECHNOLOGIES_PATH, clean_domain, load_technologies

BASE = """\
nestjs:
  name: NestJS
  docs: [docs.nestjs.com]
  image: node:24
  builds_on: []
  packages:
    - {name: typescript, major: "6"}
    - {name: typeorm, docs: typeorm.io}
  services:
    - {id: redis, image: "redis:8-alpine", port: 6379}
  test_runner: vitest
  commands: {install: npm ci, test: npx vitest run}
  vocabulary: [NestJS]
"""


def write(tmp_path, text):
    path = tmp_path / "t.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_the_shipped_file_loads_nestjs():
    techs = load_technologies(TECHNOLOGIES_PATH)
    nest = techs["nestjs"]
    assert nest.name == "NestJS" and nest.docs == ("docs.nestjs.com",)
    assert nest.doc_domains == ("docs.nestjs.com", "docs.bullmq.io", "typeorm.io")
    assert {s.id for s in nest.services} == {"postgres", "redis"}
    assert next(p for p in nest.packages if p.name == "typescript").major == "6"
    assert nest.test_command == "npx vitest run" and "NestJS" in nest.vocabulary
    assert not {"jest", "ts-jest", "@types/jest"} & {p.name for p in nest.packages}


def test_a_valid_minimal_file_loads(tmp_path):
    nest = load_technologies(write(tmp_path, BASE))["nestjs"]
    assert nest.install_command == "npm ci" and nest.packages[1].docs == "typeorm.io"


@pytest.mark.parametrize("old, new, reason", [
    ("docs: [docs.nestjs.com]", "docs: [github.com]", "github.com"),
    ("docs: [docs.nestjs.com]", "docs: [docs.nestjs.github.io]", "github.io"),
    ("docs: [docs.nestjs.com]", "docs: ['https://docs.nestjs.com']", "domain"),
    ("docs: [docs.nestjs.com]", "docs: []", "docs"),
    ("builds_on: []", "builds_on: [node]", "node"),
    ("image: node:24", "image: ''", "image"),
])
def test_bad_fields_fail_with_the_reason(tmp_path, old, new, reason):
    with pytest.raises(ValueError) as error:
        load_technologies(write(tmp_path, BASE.replace(old, new)))
    assert str(error.value).startswith("technologies.yaml:") and reason in str(error.value)


def test_duplicate_ids_packages_and_services_fail(tmp_path):
    cases = [
        (BASE + BASE, "duplicate"),
        (BASE.replace("- {name: typeorm, docs: typeorm.io}", "- {name: typescript}"), "duplicate package"),
        (BASE.replace('- {id: redis, image: "redis:8-alpine", port: 6379}',
                      "- {id: redis, image: a, port: 1}\n    - {id: redis, image: b, port: 2}"), "duplicate service"),
    ]
    for text, reason in cases:
        with pytest.raises(ValueError) as error:
            load_technologies(write(tmp_path, text))
        assert str(error.value).startswith("technologies.yaml:") and reason in str(error.value)


def test_a_broken_yaml_or_a_missing_file_fails_in_spanish(tmp_path):
    with pytest.raises(ValueError, match="technologies.yaml:"):
        load_technologies(write(tmp_path, "nestjs: [unclosed"))
    with pytest.raises(ValueError, match="technologies.yaml:"):
        load_technologies(tmp_path / "missing.yaml")
    with pytest.raises(ValueError, match="technologies.yaml:"):
        load_technologies(write(tmp_path, ""))


@pytest.mark.parametrize("text", ["? [a]\n: b\n", BASE + "? {a: 1}\n: b\n",
                                  BASE.replace("  vocabulary: [NestJS]", "  vocabulary: [NestJS]\n  ? [x]\n  : y")],
                         ids=["list-key", "mapping-key", "nested-list-key"])
def test_a_key_that_is_a_list_or_a_mapping_fails_with_the_prefix(tmp_path, text):
    with pytest.raises(ValueError) as error:
        load_technologies(write(tmp_path, text))
    assert str(error.value).startswith("technologies.yaml:") and "key" in str(error.value)


def test_clean_domain_accepts_a_clean_one():
    assert clean_domain("docs.nestjs.com") == "docs.nestjs.com"


def test_clean_domain_refuses_subdomains_of_open_publishing():
    for bad in ("raw.githubusercontent.com", "www.npmjs.com", "Docs.NestJS.com", "docs.nestjs.com/guards",
                "127.0.0.1", "github.com\n", "docs.nestjs.com\n"):
        with pytest.raises(ValueError):
            clean_domain(bad)


def test_a_package_name_with_a_trailing_newline_fails_the_load(tmp_path):
    text = BASE.replace("- {name: typescript, major: \"6\"}", "- {name: \"typescript\\n\"}")
    with pytest.raises(ValueError) as error:
        load_technologies(write(tmp_path, text))
    assert str(error.value).startswith("technologies.yaml:") and "package" in str(error.value)


def test_the_shipped_file_has_what_the_container_needs():
    nest = load_technologies(TECHNOLOGIES_PATH)["nestjs"]
    assert nest.apt == ("procps",) and nest.ports == (3100,) and nest.test_runner == "vitest"
    assert dict(nest.env)["TSC_WATCHFILE"] == "DynamicPriorityPolling"
    services = {s.id: s for s in nest.services}
    assert services["postgres"].port == 5432 and dict(services["postgres"].env) == {"POSTGRES_PASSWORD": "coach"}
    assert services["redis"].port == 6379 and services["redis"].env == ()


def test_a_minimal_file_has_empty_optional_environment_fields(tmp_path):
    nest = load_technologies(write(tmp_path, BASE))["nestjs"]
    assert nest.apt == () and nest.ports == () and nest.env == () and nest.test_runner == "vitest"
    assert nest.services[0].port == 6379 and nest.services[0].env == ()


@pytest.mark.parametrize("change, reason", [
    ("apt: ['procps; rm -rf /']", "apt"), ("apt: [\"procps\\n\"]", "apt"), ("apt: procps", "apt"),
    ("ports: [80]", "ports"), ("ports: ['3000']", "ports"), ("ports: [3000, 3000]", "ports"),
    ("ports: [true]", "ports"), ("ports: [70000]", "ports"),
    ("env: {tsc_watchfile: x}", "env"), ("env: {A: \"x\\ny\"}", "env"), ("env: {A: 1}", "env"),
    ("env: {A: \"%s\"}" % ("x" * 201), "env"), ("env: [A]", "env"),
    ("test_runner: jest", "test_runner"),
])
def test_bad_environment_fields_fail_with_the_reason(tmp_path, change, reason):
    text = BASE.replace("  vocabulary: [NestJS]", f"  vocabulary: [NestJS]\n  {change}")
    if change.startswith("test_runner"):
        text = BASE.replace("test_runner: vitest", change)
    with pytest.raises(ValueError) as error:
        load_technologies(write(tmp_path, text))
    assert str(error.value).startswith("technologies.yaml:") and reason in str(error.value)


@pytest.mark.parametrize("old, new, reason", [
    (", port: 6379}", "}", "port"), (", port: 6379}", ", port: 0}", "port"), (", port: 6379}", ", port: 70000}", "port"),
    (", port: 6379}", ", port: '6379'}", "port"), (", port: 6379}", ", port: 6379, env: {a: b}}", "env"),
])
def test_a_service_needs_its_port(tmp_path, old, new, reason):
    with pytest.raises(ValueError) as error:
        load_technologies(write(tmp_path, BASE.replace(old, new)))
    assert str(error.value).startswith("technologies.yaml:") and reason in str(error.value)


def test_a_missing_test_runner_fails(tmp_path):
    with pytest.raises(ValueError, match="test_runner"):
        load_technologies(write(tmp_path, BASE.replace("  test_runner: vitest\n", "")))


def test_the_dev_command_is_optional_text(tmp_path):
    assert load_technologies(TECHNOLOGIES_PATH)["nestjs"].dev_command == "npm run start:dev"
    assert load_technologies(write(tmp_path, BASE))["nestjs"].dev_command == ""
    with pytest.raises(ValueError, match="commands.dev"):
        load_technologies(write(tmp_path, BASE.replace("test: npx vitest run}", "test: npx vitest run, dev: [1]}")))


@pytest.mark.parametrize("dev", ["'node \"server.js'", "\"node 'server.js\"", "\"''\"", "\"'' server.js\""],
                         ids=["unbalanced-double", "unbalanced-single", "empty-word", "empty-program"])
def test_a_dev_command_that_cannot_be_split_into_a_program_fails_the_load(tmp_path, dev):
    """`render_compose` splits it with `shlex.split`: an unclosed quote would raise a raw shlex error on app startup
    (or at the end of a paid preparation), and an empty program would leave a container unable to start."""
    text = BASE.replace("test: npx vitest run}", f"test: npx vitest run, dev: {dev}}}")
    with pytest.raises(ValueError) as error:
        load_technologies(write(tmp_path, text))
    assert str(error.value).startswith("technologies.yaml:") and "commands.dev" in str(error.value)


def test_a_dev_command_with_quoted_words_loads(tmp_path):
    text = BASE.replace("test: npx vitest run}", "test: npx vitest run, dev: \"node -e 'console.log(1)'\"}")
    assert load_technologies(write(tmp_path, text))["nestjs"].dev_command == "node -e 'console.log(1)'"


def test_the_shipped_file_loads_aws_after_nestjs():
    techs = load_technologies(TECHNOLOGIES_PATH)
    assert list(techs.keys()) == ["nestjs", "aws"]
    aws = techs["aws"]
    assert aws.name == "AWS"
    assert aws.docs == ("docs.aws.amazon.com",)
    assert aws.doc_domains == ("docs.aws.amazon.com",)
    assert aws.builds_on == () and aws.ports == () and aws.dev_command == "" and aws.apt == ()
    assert aws.test_runner == "vitest" and aws.test_command == "npx vitest run"
    assert len(aws.services) == 1
    svc = aws.services[0]
    assert (svc.id, svc.image, svc.port, svc.recipe) == ("aws", "", 9297, "aws-emulator")
    pkg_names = {p.name for p in aws.packages}
    assert {"@aws-sdk/client-s3", "@aws-sdk/client-sqs", "@aws-sdk/client-dynamodb", "typescript", "vitest"} <= pkg_names
    assert 0 < len(aws.vocabulary) <= 30


@pytest.mark.parametrize("snippet, reason", [
    ("- {id: aws, image: img, recipe: aws-emulator, port: 9297}", "image"),
    ("- {id: aws, port: 9297}", "image"),
    ("- {id: aws, recipe: missing-recipe, port: 9297}", "Receta"),
    ("- {id: aws1, recipe: aws-emulator, port: 9297}\n    - {id: aws2, recipe: aws-emulator, port: 9298}",
     "share_network"),
], ids=["both-image-and-recipe", "neither-image-nor-recipe", "unknown-recipe", "two-share-network"])
def test_recipe_service_validation_rejects_bad_configs(tmp_path, snippet, reason):
    text = BASE.replace('- {id: redis, image: "redis:8-alpine", port: 6379}', snippet)
    with pytest.raises(ValueError) as error:
        load_technologies(write(tmp_path, text))
    assert str(error.value).startswith("technologies.yaml:") and reason in str(error.value)


@pytest.mark.parametrize("extra", [
    "  ports: [3100]\n",
    '  commands: {install: npm ci, test: npx vitest run, dev: "node server.js"}\n',
], ids=["with-ports", "with-dev-command"])
def test_share_network_service_forbids_ports_and_dev_command(tmp_path, extra):
    text = BASE.replace('- {id: redis, image: "redis:8-alpine", port: 6379}',
                        "- {id: aws, recipe: aws-emulator, port: 9297}")
    if "commands:" in extra:
        text = text.replace("  commands: {install: npm ci, test: npx vitest run}\n", extra)
    else:
        text = text + extra
    with pytest.raises(ValueError) as error:
        load_technologies(write(tmp_path, text))
    assert str(error.value).startswith("technologies.yaml:")


def test_env_rejects_nul_byte_in_value(tmp_path):
    text = BASE + '  env: {FOO: "abc\\0def"}\n'
    with pytest.raises(ValueError) as error:
        load_technologies(write(tmp_path, text))
    assert str(error.value).startswith("technologies.yaml:") and "env" in str(error.value)

