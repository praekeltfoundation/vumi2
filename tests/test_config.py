import logging
import os
from argparse import Namespace
from pathlib import Path
from unittest.mock import Mock

import pytest
from cattrs import ClassValidationError

from vumi2.applications.junebug_message_api.junebug_message_api import (
    JunebugMessageApiConfig,
)
from vumi2.applications.turn_channels_api.turn_channels_api import TurnChannelsApiConfig
from vumi2.config import (
    BaseConfig,
    load_config,
    load_config_from_cli,
    load_config_from_environment,
    redact,
    structure,
)
from vumi2.transports.smpp.smpp import SmppTransceiverTransportConfig
from vumi2.workers import BaseWorker


@pytest.mark.parametrize(
    "value",
    [None, "", "short", "123456789012wxyz", "a" * 100 + "wxyz", 123, b"secret"],
)
def test_redact_always_hides_entire_value(value):
    assert redact(value) == "'[REDACTED]'"


@pytest.mark.parametrize(
    ("config_class", "required", "secret_field"),
    [
        (BaseConfig, {}, "amqp_url"),
        (BaseConfig, {}, "sentry_dsn"),
        (SmppTransceiverTransportConfig, {}, "password"),
        (
            JunebugMessageApiConfig,
            {
                "connector_name": "test",
                "mo_message_url": "https://example.org",
                "auth_username": "message-user",
                "auth_password": "message-password",
            },
            "mo_message_url_auth_token",
        ),
        (
            JunebugMessageApiConfig,
            {
                "connector_name": "test",
                "mo_message_url": "https://example.org",
                "auth_username": "message-user",
                "auth_password": "message-password",
            },
            "default_event_auth_token",
        ),
        (
            JunebugMessageApiConfig,
            {
                "connector_name": "test",
                "mo_message_url": "https://example.org",
                "auth_username": "message-user",
            },
            "auth_password",
        ),
        (
            TurnChannelsApiConfig,
            {
                "connector_name": "test",
                "turn_api_url": "https://example.org",
                "auth_token": "",
                "turn_hmac_secret": "",
                "default_from_addr": "12345",
            },
            "auth_token",
        ),
        (
            TurnChannelsApiConfig,
            {
                "connector_name": "test",
                "turn_api_url": "https://example.org",
                "auth_token": "",
                "turn_hmac_secret": "",
                "default_from_addr": "12345",
            },
            "turn_hmac_secret",
        ),
    ],
)
def test_secret_config_representation(config_class, required, secret_field, caplog):
    secret = "credential-canary-94"  # noqa: S105 (Dummy credential.)
    config = structure({**required, secret_field: secret}, config_class)

    with caplog.at_level(logging.INFO):
        logging.getLogger(__name__).info("Config: %s / %r", config, config)

    assert secret not in caplog.text
    assert secret not in str(config)
    assert secret not in repr(config)
    assert f"{secret_field}='[REDACTED]'" in caplog.text
    assert "worker_concurrency=20" in caplog.text
    assert getattr(config, secret_field) == secret


async def test_worker_startup_redacts_nested_config(nursery, caplog):
    secret = "nested-credential-canary-94"  # noqa: S105 (Dummy credential.)
    config = structure({"amqp": {"password": secret}}, BaseConfig)

    with caplog.at_level(logging.INFO):
        worker = BaseWorker(nursery, Mock(), config)

    assert "Starting BaseWorker worker with config" in caplog.text
    assert "password='[REDACTED]'" in caplog.text
    assert "hostname='127.0.0.1'" in caplog.text
    assert secret not in caplog.text
    assert worker.config.amqp.password == secret


def deserialise(config: dict) -> BaseConfig:
    return structure(config, BaseConfig)


@pytest.mark.parametrize("field", ["auth_username", "auth_password"])
@pytest.mark.parametrize("value", [None, ""])
def test_junebug_requires_nonempty_credentials(field, value):
    config = {
        "connector_name": "test",
        "mo_message_url": "https://example.org",
        "auth_username": "message-user",
        "auth_password": "message-password",
    }
    if value is None:
        config.pop(field)
    else:
        config[field] = value
    with pytest.raises(ClassValidationError):
        structure(config, JunebugMessageApiConfig)


def test_default_base_config():
    """
    All fields in BaseConfig have default values.
    """
    config = deserialise({})
    assert config.amqp.hostname == "127.0.0.1"
    assert config.amqp.port == 5672
    assert config.amqp.username == "guest"
    assert config.amqp.password == "guest"  # noqa: S105 (These are fake creds.)
    assert config.amqp.vhost == "/"
    assert config.amqp_url == ""
    assert config.worker_concurrency == 20


def test_specified_base_config():
    """
    Specified values override all defaults.
    """
    config = deserialise(
        {
            "amqp": {
                "hostname": "localhost",
                "port": 1234,
                "username": "user",
                "password": "pass",
                "vhost": "/vumi",
            },
            "amqp_url": "amqp://user:pass@localhost:1234/vumi",
            "worker_concurrency": 10,
        }
    )
    assert config.amqp.hostname == "localhost"
    assert config.amqp.port == 1234
    assert config.amqp.username == "user"
    assert config.amqp.password == "pass"  # noqa: S105 (These are fake creds.)
    assert config.amqp.vhost == "/vumi"
    assert config.amqp_url == "amqp://user:pass@localhost:1234/vumi"
    assert config.worker_concurrency == 10


def test_load_config_from_environment():
    """
    Config values can be provided in environment variables.
    """
    environment = {
        "VUMI_AMQP_HOSTNAME": "localhost",
        "VUMI_AMQP_PORT": "1234",
        "VUMI_AMQP_PASSWORD": "pass",
        "VUMI_AMQP_VHOST": "/vumi",
        "VUMI_AMQP_URL": "amqp://user:pass@localhost:1234/vumi",
        "VUMI_WORKER_CONCURRENCY": "10",
    }
    config = load_config_from_environment(
        cls=BaseConfig, source=environment, prefix="vumi"
    )

    assert config == {
        "amqp": {
            "hostname": "localhost",
            "port": "1234",
            "password": "pass",
            "vhost": "/vumi",
        },
        "amqp_url": "amqp://user:pass@localhost:1234/vumi",
        "worker_concurrency": "10",
    }
    config_obj = deserialise(config)
    assert config_obj.amqp.username == "guest"


def test_load_config_from_cli():
    """
    Config values can be provided as cli args.
    """
    # Make sure we don't have a stray config file set in the environment.
    assert "VUMI_CONFIG_FILE" not in os.environ

    cli = Namespace()
    # For CLI, non-specified values are None
    cli.amqp_host = None
    cli.amqp_port = "1234"
    cli.worker_concurrency = "5"

    config = load_config_from_cli(cli)
    assert config == {
        "amqp": {
            "port": "1234",
        },
        "worker_concurrency": "5",
    }

    config_obj = deserialise(config)
    assert config_obj.amqp.port == 1234
    assert config_obj.worker_concurrency == 5


def test_load_config_from_multiple_sources(monkeypatch, tmp_path):
    """
    Configs from multiple sources are overlaid such that CLI args take
    priority, followed by envvars, with the config file only applying for
    fields not specified elsewhere.
    """

    # CLI config should override environment config
    cli = Namespace()
    cli.worker_concurrency = "5"
    # Environment config should override file config
    monkeypatch.setenv("WORKER_CONCURRENCY", "15")
    monkeypatch.setenv("AMQP_HOSTNAME", "localhost")

    config_path = tmp_path / "test-config.yaml"
    config_path.write_text(
        """
        amqp:
            hostname: overwritten
            port: 1234
        worker_concurrency: 10
        """
    )
    monkeypatch.setenv("VUMI_CONFIG_FILE", str(config_path))

    config = load_config(cli=cli)
    assert config.amqp.port == 1234
    assert config.amqp.hostname == "localhost"
    assert config.worker_concurrency == 5


def test_no_config_file():
    """
    If `VUMI_CONFIG_FILE` is unset (or empty), we don't try to load a
    config file.
    """
    # Make sure we don't have a stray config file set in the environment.
    assert "VUMI_CONFIG_FILE" not in os.environ

    # Load a config with no cli args, assuming no other config-related envvars
    # are set. This should give us default values for everything.
    config = load_config(cli=Namespace())
    assert config == BaseConfig()


def test_no_default_config_file(monkeypatch, tmp_path):
    """
    Previously, we looked for "config.yaml" in the current dir if
    `VUMI_CONFIG_FILE` wasn't specified. This is no longer the case.
    """
    # Make sure we don't have a stray config file set in the environment.
    assert "VUMI_CONFIG_FILE" not in os.environ

    # Change to tmp_dir so we know we're running in a place it's safe to write
    # stuff to.
    monkeypatch.chdir(tmp_path)

    # Write a config file with a guaranteed non-default value in it.
    wc = BaseConfig().worker_concurrency + 1
    Path("config.yaml").write_text(f"worker_concurrency: {wc}")

    # Load a config with no cli args, assuming no other config-related envvars
    # are set. This should give us default values for everything unless we're
    # loading "config.yaml".
    config = load_config(cli=Namespace())
    assert config == BaseConfig()


def test_missing_config_file(monkeypatch, tmp_path):
    """
    If a path to a config file is explicitly provided, it's an error for
    the file to not be there.
    """
    # tmp_path was created for this test and is guaranteed to be empty.
    monkeypatch.setenv("VUMI_CONFIG_FILE", str(tmp_path / "404.yaml"))

    with pytest.raises(FileNotFoundError):
        load_config(cli=Namespace())


def test_extra_field_warnings_logged(caplog):
    """
    Extra fields are logged as warnings, but don't fail validation.
    """
    config = deserialise(
        {
            "amqp": {
                "vhost": "/vumi",
                "not_amqp": "blah",
            },
            "worker_concurrency": 10,
            "extra": "value",
        }
    )
    assert config.amqp.vhost == "/vumi"
    assert config.worker_concurrency == 10

    logs = [log.message for log in caplog.records if log.levelno >= logging.WARNING]
    assert logs == [
        "Config error: extra fields found (not_amqp) @ BaseConfig.amqp",
        "Config error: extra fields found (extra) @ BaseConfig",
    ]


def test_config_validation_warnings_logged(caplog):
    """
    All validation failures are logged as warnings.
    """
    with pytest.raises(ClassValidationError):
        deserialise(
            {
                "amqp": {
                    "vhost": "/vumi",
                    "port": "eleventy one",
                },
                "worker_concurrency": 10,
                "extra": "value",
            }
        )

    logs = [log.message for log in caplog.records if log.levelno >= logging.WARNING]
    assert logs == [
        "Config error: invalid value for type, expected int @ BaseConfig.amqp.port",
        "Config error: extra fields found (extra) @ BaseConfig",
    ]
