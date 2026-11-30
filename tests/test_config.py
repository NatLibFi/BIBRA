"""Tests for project configuration management."""

from pathlib import Path

import pytest

from bibra.backend.config import parse_bool_or_str, parse_int_or_str
from bibra.backend.dummy import DummyBackend
from bibra.config import (
    BackendConfigError,
    ConfigFileNotFoundError,
    ConfigParseError,
    ProjectConfig,
    ProjectRegistry,
)
from bibra.net_security import (
    URL_FETCH_DIRECT,
    UrlFetchPolicy,
    load_url_fetch_policy,
)
from bibra.pages import DEFAULT_PAGES, MAX_PAGES


class TestProjectRegistry:
    """Tests for ProjectRegistry."""

    def test_load_from_toml(self, tmp_path: Path):
        """Test loading projects from a TOML file."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text('[project1]\nname = "Test Project"\nbackend = "dummy"\n')

        registry = ProjectRegistry(str(config_file))
        projects = registry.load()

        assert len(projects) == 1
        assert "project1" in projects
        assert projects["project1"].name == "Test Project"
        assert projects["project1"].backend == "dummy"

    def test_load_multiple_projects(self, tmp_path: Path):
        """Test loading multiple projects from a TOML file."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            '[proj_a]\nname = "Project A"\nbackend = "dummy"\n\n'
            '[proj_b]\nname = "Project B"\nbackend = "dummy"\n'
        )

        registry = ProjectRegistry(str(config_file))
        projects = registry.load()

        assert len(projects) == 2
        assert projects["proj_a"].name == "Project A"
        assert projects["proj_b"].name == "Project B"

    def test_env_var_interpolation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """Test that environment variables are interpolated in config values."""
        monkeypatch.setenv("MY_PROJECT_NAME", "Interpolated Name")
        monkeypatch.setenv("MY_ENDPOINT", "http://example.com")

        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            '[test_project]\nname = "${MY_PROJECT_NAME}"\n'
            'backend = "dummy"\nendpoint = "${MY_ENDPOINT}"\n'
        )

        registry = ProjectRegistry(str(config_file))
        projects = registry.load()

        assert projects["test_project"].name == "Interpolated Name"
        assert projects["test_project"].endpoint == "http://example.com"

    def test_missing_env_var_preserved(self, tmp_path: Path):
        """Test that missing env vars preserve the original placeholder."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            '[test_project]\nname = "${UNDEFINED_VAR}"\nbackend = "dummy"\n'
        )

        registry = ProjectRegistry(str(config_file))
        projects = registry.load()

        assert projects["test_project"].name == "${UNDEFINED_VAR}"

    def test_get_backend(self, tmp_path: Path):
        """Test getting a backend instance by project ID."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text('[test_project]\nname = "Test"\nbackend = "dummy"\n')

        registry = ProjectRegistry(str(config_file))
        registry.load()
        backend = registry.get_backend("test_project")

        assert isinstance(backend, DummyBackend)

    def test_get_backend_unknown_project(self, tmp_path: Path):
        """Test that unknown project raises ValueError."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text('[test_project]\nname = "Test"\nbackend = "dummy"\n')

        registry = ProjectRegistry(str(config_file))
        registry.load()

        with pytest.raises(ValueError, match="Unknown project: nonexistent"):
            registry.get_backend("nonexistent")

    def test_get_backend_unknown_backend_type(self, tmp_path: Path):
        """Test that unknown backend type raises BackendConfigError during load."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            '[test_project]\nname = "Test"\nbackend = "nonexistent_backend"\n'
        )

        registry = ProjectRegistry(str(config_file))
        # load() validates backend type and raises BackendConfigError
        with pytest.raises(BackendConfigError, match="Unknown backend type"):
            registry.load()

    def test_get_backend_unknown_backend_type_in_get_backend(self, tmp_path: Path):
        """Test that get_backend raises BackendConfigError for unknown backend type.

        This tests the safety check inside get_backend() that catches cases where
        the project config has an unrecognized backend type. We bypass load()
        validation by manually setting _projects with an invalid backend.
        """
        config_file = tmp_path / "projects.toml"
        config_file.write_text('[test_project]\nname = "Test"\nbackend = "dummy"\n')

        registry = ProjectRegistry(str(config_file))
        registry.load()

        # Manually inject a project with an unknown backend to test get_backend check
        registry._projects["test_project"] = ProjectConfig(
            id="test_project",
            name="Test",
            backend="nonexistent_backend",
        )

        with pytest.raises(
            BackendConfigError, match="Unknown backend type for project"
        ):
            registry.get_backend("test_project")

    def test_list_projects(self, tmp_path: Path):
        """Test listing projects."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            '[proj1]\nname = "Project 1"\nbackend = "dummy"\n\n'
            '[proj2]\nname = "Project 2"\nbackend = "dummy"\n'
        )

        registry = ProjectRegistry(str(config_file))
        registry.load()
        projects = registry.list_projects()

        assert len(projects) == 2
        assert projects[0]["id"] == "proj1"
        assert projects[0]["name"] == "Project 1"
        assert projects[1]["id"] == "proj2"
        assert projects[1]["name"] == "Project 2"

    def test_default_config_path(self, monkeypatch: pytest.MonkeyPatch):
        """Test that default config path is used when no path is provided."""
        monkeypatch.delenv("BIBRA_CONFIG", raising=False)

        registry = ProjectRegistry()
        assert registry._config_path == "projects.toml"

    def test_env_var_config_path(self, monkeypatch: pytest.MonkeyPatch):
        """Test that BIBRA_CONFIG env var sets the config path."""
        monkeypatch.setenv("BIBRA_CONFIG", "/custom/path.toml")

        registry = ProjectRegistry()
        assert registry._config_path == "/custom/path.toml"

    def test_empty_config_path_fallback(self, monkeypatch: pytest.MonkeyPatch):
        """Test that empty config_path falls back to default."""
        monkeypatch.delenv("BIBRA_CONFIG", raising=False)
        registry = ProjectRegistry("")
        assert registry._config_path == "projects.toml"

    def test_whitespace_config_path_fallback(self, monkeypatch: pytest.MonkeyPatch):
        """Test that whitespace-only config_path falls back to default."""
        monkeypatch.delenv("BIBRA_CONFIG", raising=False)
        registry = ProjectRegistry("   ")
        assert registry._config_path == "projects.toml"

    def test_empty_env_var_config_path_fallback(self, monkeypatch: pytest.MonkeyPatch):
        """Test that empty BIBRA_CONFIG env var falls back to default."""
        monkeypatch.setenv("BIBRA_CONFIG", "")
        registry = ProjectRegistry()
        assert registry._config_path == "projects.toml"

    def test_whitespace_env_var_config_path_fallback(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """Test that whitespace-only BIBRA_CONFIG env var falls back to default."""
        monkeypatch.setenv("BIBRA_CONFIG", "   ")
        registry = ProjectRegistry()
        assert registry._config_path == "projects.toml"

    def test_default_config_section(self, tmp_path: Path):
        """Test that [defaults] section provides default values for all projects."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            '[defaults]\napi_key = "default-key"\n\n'
            '[proj_a]\nname = "Project A"\nbackend = "dummy"\n\n'
            '[proj_b]\nname = "Project B"\nbackend = "dummy"\n'
        )

        registry = ProjectRegistry(str(config_file))
        projects = registry.load()

        assert len(projects) == 2
        assert projects["proj_a"].api_key == "default-key"
        assert projects["proj_b"].api_key == "default-key"

    def test_project_overrides_defaults(self, tmp_path: Path):
        """Test that project-specific values override [defaults] defaults."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            '[defaults]\napi_key = "default-key"\n\n'
            '[proj_a]\nname = "Project A"\nbackend = "dummy"\n'
            'api_key = "project-a-key"\n\n'
            '[proj_b]\nname = "Project B"\nbackend = "dummy"\n'
        )

        registry = ProjectRegistry(str(config_file))
        projects = registry.load()

        assert projects["proj_a"].api_key == "project-a-key"
        assert projects["proj_b"].api_key == "default-key"

    def test_defaults_with_env_vars(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """Test that env var interpolation works on [defaults] defaults."""
        monkeypatch.setenv("DEFAULT_KEY", "interpolated-key")

        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            '[defaults]\napi_key = "${DEFAULT_KEY}"\n\n'
            '[proj_a]\nname = "Project A"\nbackend = "dummy"\n'
        )

        registry = ProjectRegistry(str(config_file))
        projects = registry.load()

        assert projects["proj_a"].api_key == "interpolated-key"

    def test_extra_headers_inline_table_from_toml(self, tmp_path: Path):
        """Test that extra_headers inline table is parsed from TOML."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            "[test_project]\n"
            'name = "Test"\n'
            'backend = "dummy"\n'
            'extra_headers = { X-Title = "BIBRA" }\n'
        )

        registry = ProjectRegistry(str(config_file))
        projects = registry.load()

        assert projects["test_project"].extra_headers == {"X-Title": "BIBRA"}
        assert "extra_headers" not in projects["test_project"].extra

    def test_extra_headers_subtable_from_toml(self, tmp_path: Path):
        """Test that extra_headers sub-table (multiple headers) is parsed."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            "[test_project]\n"
            'name = "Test"\n'
            'backend = "dummy"\n\n'
            "[test_project.extra_headers]\n"
            'X-Title = "BIBRA"\n'
            'HTTP-Referer = "https://example.com"\n'
        )

        registry = ProjectRegistry(str(config_file))
        projects = registry.load()

        assert projects["test_project"].extra_headers == {
            "X-Title": "BIBRA",
            "HTTP-Referer": "https://example.com",
        }

    def test_extra_headers_env_var_interpolation(self, tmp_path: Path, monkeypatch):
        """Test that env vars are interpolated in extra_headers values."""
        monkeypatch.setenv("PROXY_TOKEN", "secret-token")

        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            "[test_project]\n"
            'name = "Test"\n'
            'backend = "dummy"\n'
            'extra_headers = { X-Proxy-Token = "${PROXY_TOKEN}" }\n'
        )

        registry = ProjectRegistry(str(config_file))
        projects = registry.load()

        assert projects["test_project"].extra_headers == {
            "X-Proxy-Token": "secret-token"
        }

    def test_extra_headers_defaults_and_override(self, tmp_path: Path):
        """Test extra_headers merging from [defaults] with project override."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            "[defaults]\n"
            'extra_headers = { X-Title = "default" }\n\n'
            "[proj_a]\n"
            'name = "Project A"\n'
            'backend = "dummy"\n\n'
            "[proj_b]\n"
            'name = "Project B"\n'
            'backend = "dummy"\n'
            'extra_headers = { X-Title = "override" }\n'
        )

        registry = ProjectRegistry(str(config_file))
        projects = registry.load()

        assert projects["proj_a"].extra_headers == {"X-Title": "default"}
        assert projects["proj_b"].extra_headers == {"X-Title": "override"}

    def test_extra_headers_invalid_type_raises(self, tmp_path: Path):
        """Test that non-table extra_headers raises BackendConfigError."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            "[test_project]\n"
            'name = "Test"\n'
            'backend = "dummy"\n'
            'extra_headers = "not-a-table"\n'
        )

        registry = ProjectRegistry(str(config_file))
        with pytest.raises(BackendConfigError, match="Invalid extra_headers"):
            registry.load()

    def test_extra_headers_non_string_value_raises(self, tmp_path: Path):
        """Test that extra_headers with non-string values raises BackendConfigError."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            "[test_project]\n"
            'name = "Test"\n'
            'backend = "dummy"\n'
            "extra_headers = { X-Retry = 3 }\n"
        )

        registry = ProjectRegistry(str(config_file))
        with pytest.raises(BackendConfigError, match="Invalid extra_headers"):
            registry.load()

    def test_non_string_toml_values(self, tmp_path: Path):
        """Test that non-string TOML values are handled without crashing."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text('[test_project]\nname = 123\nbackend = "dummy"\n')

        registry = ProjectRegistry(str(config_file))
        projects = registry.load()

        assert projects["test_project"].name == "123"

    def test_non_string_default_values(self, tmp_path: Path):
        """Test that non-string default values are passed through unchanged."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            "[defaults]\nmodel = 42\n\n[test_project]\n"
            'name = "Test"\nbackend = "dummy"\n'
        )

        registry = ProjectRegistry(str(config_file))
        projects = registry.load()

        assert projects["test_project"].extra["model"] == 42


class TestProjectPagesNormalization:
    """Tests for project pages normalization in list_projects."""

    def _registry_with_pages(self, tmp_path: Path, pages_toml: str) -> ProjectRegistry:
        """Build a registry for one project with the given pages TOML value."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            f'[proj_a]\nname = "Project A"\nbackend = "dummy"\n{pages_toml}'
        )
        registry = ProjectRegistry(str(config_file))
        registry.load()
        return registry

    def _listed_pages(self, registry: ProjectRegistry) -> list[int]:
        return registry.list_projects()[0]["pages"]

    def test_unset_pages_fall_back_to_default(self, tmp_path: Path):
        """A project without a pages setting lists the default pages."""
        registry = self._registry_with_pages(tmp_path, "")

        assert self._listed_pages(registry) == list(DEFAULT_PAGES)

    def test_valid_list_is_normalized(self, tmp_path: Path):
        """A valid pages list is surfaced as normalized page numbers."""
        registry = self._registry_with_pages(tmp_path, "pages = [1, 2, 3, 4, -1]\n")

        assert self._listed_pages(registry) == [1, 2, 3, 4, -1]

    def test_spec_string_is_normalized(self, tmp_path: Path):
        """A page spec string is parsed to a normalized page list."""
        registry = self._registry_with_pages(tmp_path, 'pages = "1-4,-2--1"\n')

        assert self._listed_pages(registry) == [1, 2, 3, 4, -2, -1]

    def test_list_over_max_pages_falls_back_to_default(self, tmp_path: Path):
        """A list longer than MAX_PAGES falls back to the default pages."""
        pages = list(range(1, MAX_PAGES + 2))
        registry = self._registry_with_pages(tmp_path, f"pages = {pages}\n")

        assert self._listed_pages(registry) == list(DEFAULT_PAGES)

    def test_spec_string_over_max_pages_falls_back_to_default(self, tmp_path: Path):
        """A spec string over MAX_PAGES falls back to the default pages."""
        registry = self._registry_with_pages(tmp_path, f'pages = "1-{MAX_PAGES + 1}"\n')

        assert self._listed_pages(registry) == list(DEFAULT_PAGES)

    def test_list_with_page_zero_falls_back_to_default(self, tmp_path: Path):
        """A pages list containing 0 falls back to the default pages."""
        registry = self._registry_with_pages(tmp_path, "pages = [1, 0, 2]\n")

        assert self._listed_pages(registry) == list(DEFAULT_PAGES)

    def test_spec_string_with_page_zero_falls_back_to_default(self, tmp_path: Path):
        """A spec string containing page 0 falls back to the default pages."""
        registry = self._registry_with_pages(tmp_path, 'pages = "1,0,2"\n')

        assert self._listed_pages(registry) == list(DEFAULT_PAGES)

    def test_numeric_string_items_are_coerced_like_backends(self, tmp_path: Path):
        """Numeric string items are coerced to ints, same as the backend lax
        PagesList validation, so the value is surfaced, not a fallback."""
        registry = self._registry_with_pages(tmp_path, 'pages = ["1", 2]\n')

        assert self._listed_pages(registry) == [1, 2]

    @pytest.mark.parametrize(
        "pages_toml",
        ['pages = ["a", 2]', "pages = true", "pages = 5"],
        ids=["non-numeric-item", "bool", "scalar-int"],
    )
    def test_non_numeric_pages_fall_back_to_default(
        self, tmp_path: Path, pages_toml: str
    ):
        """Pages values with non-integer items fall back to the default pages."""
        registry = self._registry_with_pages(tmp_path, pages_toml)

        assert self._listed_pages(registry) == list(DEFAULT_PAGES)

    def test_invalid_string_falls_back_with_warning(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ):
        """An invalid spec string falls back to the default pages with a warning."""
        registry = self._registry_with_pages(tmp_path, 'pages = "bogus"\n')

        assert self._listed_pages(registry) == list(DEFAULT_PAGES)
        assert "Invalid pages setting" in caplog.text
        assert "proj_a" in caplog.text
        assert "'bogus'" in caplog.text

    def test_valid_pages_do_not_log_warning(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ):
        """Valid pages values (list and spec string) do not log a warning."""
        for pages_toml in ("pages = [1, 2, 3]", 'pages = "2,-3--1"'):
            registry = self._registry_with_pages(tmp_path, pages_toml)

            assert self._listed_pages(registry)
            assert "Invalid pages setting" not in caplog.text


class TestProjectConfig:
    """Tests for ProjectConfig."""

    def test_defaults(self):
        """Test ProjectConfig with minimal fields."""
        config = ProjectConfig(id="test", name="Test", backend="dummy")
        assert config.id == "test"
        assert config.name == "Test"
        assert config.backend == "dummy"
        assert config.endpoint is None
        assert config.api_key is None
        assert config.extra_headers is None
        assert config.extra == {}

    def test_full_config(self):
        """Test ProjectConfig with extra backend-specific options."""
        config = ProjectConfig(
            id="test",
            name="Test",
            backend="nuextract",
            endpoint="http://example.com",
            api_key="secret",
            extra_headers={"X-Title": "BIBRA"},
            extra={
                "model": "nuextract3",
                "thinking": True,
                "instructions": "Custom instructions",
                "dpi": 200,
            },
        )
        assert config.endpoint == "http://example.com"
        assert config.api_key == "secret"
        assert config.extra_headers == {"X-Title": "BIBRA"}
        assert config.extra["model"] == "nuextract3"
        assert config.extra["thinking"] is True
        assert config.extra["instructions"] == "Custom instructions"
        assert config.extra["dpi"] == 200

    def test_load_dpi_from_toml(self, tmp_path: Path):
        """Test loading dpi from TOML ends up in extra dict."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            '[test_project]\nname = "Test"\nbackend = "nuextract"\n'
            'model = "nuextract3"\ndpi = 200\n'
        )

        registry = ProjectRegistry(str(config_file))
        projects = registry.load()

        assert projects["test_project"].extra["dpi"] == 200

    def test_load_thinking_from_toml(self, tmp_path: Path):
        """Test loading thinking from TOML ends up in extra dict."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            '[test_project]\nname = "Test"\nbackend = "nuextract"\n'
            'model = "nuextract3"\nthinking = true\n'
        )

        registry = ProjectRegistry(str(config_file))
        projects = registry.load()

        assert projects["test_project"].extra["thinking"] is True

    def test_load_backend_config_with_dpi(self, tmp_path: Path):
        """Test that dpi is passed to backend config via build_config."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            '[test_project]\nname = "Test"\nbackend = "nuextract"\n'
            'model = "nuextract3"\ndpi = 250\n'
        )

        registry = ProjectRegistry(str(config_file))
        registry.load()
        backend = registry.get_backend("test_project")

        assert backend.cfg.dpi == 250

    def test_load_invalid_backend_type(self, tmp_path: Path):
        """Test that load raises BackendConfigError for unknown backend types."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text('[test_project]\nname = "Test"\nbackend = "foobar"\n')

        registry = ProjectRegistry(str(config_file))

        with pytest.raises(
            BackendConfigError,
            match="Unknown backend type 'foobar' for project 'test_project'",
        ):
            registry.load()

    def test_load_missing_backend_type(self, tmp_path: Path):
        """Test that load raises BackendConfigError when backend is not specified."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text('[test_project]\nname = "Test"\n')

        registry = ProjectRegistry(str(config_file))

        with pytest.raises(BackendConfigError, match="Missing backend type"):
            registry.load()

    def test_load_missing_config_file(self, tmp_path: Path):
        """Test that ConfigFileNotFoundError is raised when config file is missing."""
        registry = ProjectRegistry(str(tmp_path / "nonexistent.toml"))

        with pytest.raises(ConfigFileNotFoundError, match="Config file not found"):
            registry.load()

    def test_load_invalid_toml(self, tmp_path: Path):
        """Test that ConfigParseError is raised when TOML is malformed."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text("[invalid\nthis is not valid toml{{{")

        registry = ProjectRegistry(str(config_file))

        with pytest.raises(ConfigParseError, match="Failed to parse"):
            registry.load()

    def test_env_var_interpolation_on_thinking_string(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """Test that env var interpolation works on thinking string values."""
        monkeypatch.setenv("THINKING_MODE", "true")

        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            '[test_project]\nname = "Test"\nbackend = "nuextract"\n'
            'model = "nuextract3"\nthinking = "${THINKING_MODE}"\n'
        )

        registry = ProjectRegistry(str(config_file))
        projects = registry.load()

        assert projects["test_project"].extra["thinking"] == "true"

    def test_env_var_interpolation_on_dpi_string(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """Test that env var interpolation works on dpi string values."""
        monkeypatch.setenv("DPI_VALUE", "300")

        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            '[test_project]\nname = "Test"\nbackend = "nuextract"\n'
            'model = "nuextract3"\ndpi = "${DPI_VALUE}"\n'
        )

        registry = ProjectRegistry(str(config_file))
        projects = registry.load()

        assert projects["test_project"].extra["dpi"] == "300"

    def test_invalid_extra_keys_raise_backend_config_error(self, tmp_path: Path):
        """Test that unknown extra keys produce a clear BackendConfigError."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            "[test_project]\n"
            'name = "Test"\n'
            'backend = "greylitlm"\n'
            'unknown_key = "bad_value"\n'
        )

        registry = ProjectRegistry(str(config_file))
        registry.load()

        with pytest.raises(BackendConfigError) as exc_info:
            registry.get_backend("test_project")

        error_msg = str(exc_info.value)
        assert "test_project" in error_msg
        assert "greylitlm" in error_msg

    def test_greylitlm_system_prompt_from_toml(self, tmp_path: Path):
        """Test that system_prompt from TOML flows through extra to GreyLitLMConfig."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            "[test_project]\n"
            'name = "Test"\n'
            'backend = "greylitlm"\n'
            'system_prompt = "Custom librarian prompt"\n'
        )

        registry = ProjectRegistry(str(config_file))
        registry.load()
        backend = registry.get_backend("test_project")

        assert backend.cfg.system_prompt == "Custom librarian prompt"

    def test_greylitlm_instructions_from_toml(self, tmp_path: Path):
        """Test that instructions from TOML flows through extra to GreyLitLMConfig."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            "[test_project]\n"
            'name = "Test"\n'
            'backend = "greylitlm"\n'
            'instructions = "Extract authors and year only"\n'
        )

        registry = ProjectRegistry(str(config_file))
        registry.load()
        backend = registry.get_backend("test_project")

        assert backend.cfg.instructions == "Extract authors and year only"


class TestParseBoolOrStr:
    """Tests for parse_bool_or_str validator."""

    def test_bool_true_passed_through(self):
        assert parse_bool_or_str(True) is True

    def test_bool_false_passed_through(self):
        assert parse_bool_or_str(False) is False

    def test_int_zero_returns_false(self):
        assert parse_bool_or_str(0) is False

    def test_int_nonzero_returns_true(self):
        assert parse_bool_or_str(1) is True

    def test_int_nonzero_negative_returns_true(self):
        assert parse_bool_or_str(-1) is True

    def test_string_true_returns_true(self):
        assert parse_bool_or_str("true") is True

    def test_string_1_returns_true(self):
        assert parse_bool_or_str("1") is True

    def test_string_with_whitespace(self):
        assert parse_bool_or_str("  true  ") is True

    def test_string_false_returns_false(self):
        assert parse_bool_or_str("false") is False

    def test_string_0_returns_false(self):
        assert parse_bool_or_str("0") is False

    def test_string_yes_returns_false_with_warning(
        self, caplog: pytest.LogCaptureFixture
    ):
        assert parse_bool_or_str("yes") is False
        assert "Unrecognized bool value" in caplog.text
        assert "'yes'" in caplog.text

    def test_string_maybe_returns_false_with_warning(
        self, caplog: pytest.LogCaptureFixture
    ):
        assert parse_bool_or_str("maybe") is False
        assert "Unrecognized bool value" in caplog.text

    def test_string_2_returns_false_with_warning(
        self, caplog: pytest.LogCaptureFixture
    ):
        assert parse_bool_or_str("2") is False
        assert "Unrecognized bool value" in caplog.text


class TestParseIntOrStr:
    """Tests for parse_int_or_str validator."""

    def test_int_passed_through(self):
        assert parse_int_or_str(42) == 42

    def test_string_number(self):
        assert parse_int_or_str("42") == 42

    def test_string_negative_number(self):
        assert parse_int_or_str("-5") == -5

    def test_string_with_whitespace(self):
        assert parse_int_or_str("  10  ") == 10

    def test_string_invalid_returns_zero_with_warning(
        self, caplog: pytest.LogCaptureFixture
    ):
        assert parse_int_or_str("abc") == 0
        assert "Unrecognized int value" in caplog.text
        assert "'abc'" in caplog.text

    def test_string_float_returns_zero_with_warning(
        self, caplog: pytest.LogCaptureFixture
    ):
        assert parse_int_or_str("3.14") == 0
        assert "Unrecognized int value" in caplog.text

    def test_empty_string_returns_zero_with_warning(
        self, caplog: pytest.LogCaptureFixture
    ):
        assert parse_int_or_str("") == 0
        assert "Unrecognized int value" in caplog.text

    def test_whitespace_only_returns_zero_with_warning(
        self, caplog: pytest.LogCaptureFixture
    ):
        assert parse_int_or_str("   ") == 0
        assert "Unrecognized int value" in caplog.text


class TestLoadUrlFetchPolicy:
    """Tests for load_url_fetch_policy and UrlFetchPolicy."""

    URL_ENV_VARS = (
        "BIBRA_URL_PROXY",
        "BIBRA_URL_SCHEMES",
        "BIBRA_URL_CONTENT_TYPES",
        "BIBRA_URL_MAX_BYTES",
        "BIBRA_URL_TIMEOUT",
        "BIBRA_URL_MAX_REDIRECTS",
        "BIBRA_URL_ALLOW_IP_HOSTS",
    )

    @pytest.fixture(autouse=True)
    def _clean_env(self, monkeypatch):
        for var in self.URL_ENV_VARS:
            monkeypatch.delenv(var, raising=False)

    def test_defaults_when_nothing_set(self):
        """Default policy: proxy required, https-only, PDF only."""
        policy = load_url_fetch_policy()

        assert isinstance(policy, UrlFetchPolicy)
        assert policy.proxy is None
        assert policy.proxy_required is True
        assert policy.schemes == ("https",)
        assert policy.content_types == ("application/pdf",)
        assert policy.max_bytes == 50 * 1024 * 1024
        assert policy.timeout == 30
        assert policy.max_redirects == 5
        assert policy.allow_ip_hosts is False

    def test_proxy_url(self, monkeypatch):
        """A non-sentinel BIBRA_URL_PROXY value is used as the proxy URL."""
        monkeypatch.setenv("BIBRA_URL_PROXY", "http://proxy.example.com:8080")

        policy = load_url_fetch_policy()

        assert policy.proxy == "http://proxy.example.com:8080"
        assert policy.proxy_required is False

    def test_proxy_direct_sentinel(self, monkeypatch):
        """The literal value 'direct' enables direct egress with validation."""
        monkeypatch.setenv("BIBRA_URL_PROXY", "direct")

        policy = load_url_fetch_policy()

        assert policy.proxy == "direct"
        assert policy.proxy_required is False

    def test_proxy_direct_is_case_sensitive(self, monkeypatch):
        """'Direct' is not the sentinel and is treated as a proxy URL."""
        monkeypatch.setenv("BIBRA_URL_PROXY", "Direct")

        policy = load_url_fetch_policy()

        assert policy.proxy == "Direct"

    def test_proxy_blank_means_refused(self, monkeypatch):
        """A blank BIBRA_URL_PROXY means URL fetching is refused."""
        monkeypatch.setenv("BIBRA_URL_PROXY", "   ")

        policy = load_url_fetch_policy()

        assert policy.proxy is None
        assert policy.proxy_required is True

    def test_cli_fallback_unset_proxy_means_direct(self, monkeypatch):
        """cli_fallback=True: an unset proxy is treated as 'direct'."""
        monkeypatch.delenv("BIBRA_URL_PROXY", raising=False)

        policy = load_url_fetch_policy(cli_fallback=True)

        assert policy.proxy == URL_FETCH_DIRECT
        assert policy.proxy_required is False

    def test_cli_fallback_explicit_proxy_unchanged(self, monkeypatch):
        """cli_fallback=True never overrides an explicitly set proxy."""
        monkeypatch.setenv("BIBRA_URL_PROXY", "http://proxy.example.com:8080")

        policy = load_url_fetch_policy(cli_fallback=True)

        assert policy.proxy == "http://proxy.example.com:8080"

    def test_cli_fallback_blank_proxy_means_direct(self, monkeypatch):
        """cli_fallback=True: a blank (whitespace) proxy is treated as
        'direct', same as unset."""
        monkeypatch.setenv("BIBRA_URL_PROXY", "   ")

        policy = load_url_fetch_policy(cli_fallback=True)

        assert policy.proxy == URL_FETCH_DIRECT

    def test_schemes_custom(self, monkeypatch):
        """BIBRA_URL_SCHEMES is parsed as a comma-separated list."""
        monkeypatch.setenv("BIBRA_URL_SCHEMES", "https, http ,ftp")

        policy = load_url_fetch_policy()

        assert policy.schemes == ("https", "http", "ftp")

    def test_schemes_blank_falls_back_to_default(self, monkeypatch):
        """A blank BIBRA_URL_SCHEMES falls back to the https default."""
        monkeypatch.setenv("BIBRA_URL_SCHEMES", " , ,")

        policy = load_url_fetch_policy()

        assert policy.schemes == ("https",)

    def test_content_types_custom(self, monkeypatch):
        """BIBRA_URL_CONTENT_TYPES is parsed as a comma-separated list."""
        monkeypatch.setenv("BIBRA_URL_CONTENT_TYPES", "application/pdf, image/png")

        policy = load_url_fetch_policy()

        assert policy.content_types == ("application/pdf", "image/png")

    def test_max_bytes_custom(self, monkeypatch):
        """BIBRA_URL_MAX_BYTES accepts a positive integer."""
        monkeypatch.setenv("BIBRA_URL_MAX_BYTES", "1024")

        policy = load_url_fetch_policy()

        assert policy.max_bytes == 1024

    def test_max_bytes_invalid_falls_back_to_default(self, monkeypatch):
        """A non-numeric BIBRA_URL_MAX_BYTES falls back to the default."""
        monkeypatch.setenv("BIBRA_URL_MAX_BYTES", "huge")

        policy = load_url_fetch_policy()

        assert policy.max_bytes == 50 * 1024 * 1024

    def test_max_bytes_non_positive_falls_back_to_default(self, monkeypatch):
        """A non-positive BIBRA_URL_MAX_BYTES falls back to the default."""
        monkeypatch.setenv("BIBRA_URL_MAX_BYTES", "-5")

        policy = load_url_fetch_policy()

        assert policy.max_bytes == 50 * 1024 * 1024

    def test_timeout_custom(self, monkeypatch):
        """BIBRA_URL_TIMEOUT accepts a positive integer (seconds)."""
        monkeypatch.setenv("BIBRA_URL_TIMEOUT", "2")

        policy = load_url_fetch_policy()

        assert policy.timeout == 2

    def test_timeout_invalid_falls_back_to_default(self, monkeypatch):
        """A non-numeric BIBRA_URL_TIMEOUT falls back to the default."""
        monkeypatch.setenv("BIBRA_URL_TIMEOUT", "soon")

        policy = load_url_fetch_policy()

        assert policy.timeout == 30

    def test_max_redirects_custom(self, monkeypatch):
        """BIBRA_URL_MAX_REDIRECTS accepts a positive integer."""
        monkeypatch.setenv("BIBRA_URL_MAX_REDIRECTS", "2")

        policy = load_url_fetch_policy()

        assert policy.max_redirects == 2

    def test_allow_ip_hosts_truthy_values(self, monkeypatch):
        """BIBRA_URL_ALLOW_IP_HOSTS accepts common truthy spellings."""
        for value in ("1", "true", "TRUE", "yes", "on"):
            monkeypatch.setenv("BIBRA_URL_ALLOW_IP_HOSTS", value)
            assert load_url_fetch_policy().allow_ip_hosts is True

    def test_allow_ip_hosts_falsy_values(self, monkeypatch):
        """BIBRA_URL_ALLOW_IP_HOSTS accepts common falsy spellings."""
        for value in ("0", "false", "no", "off", "garbage"):
            monkeypatch.setenv("BIBRA_URL_ALLOW_IP_HOSTS", value)
            assert load_url_fetch_policy().allow_ip_hosts is False

    def test_policy_is_frozen(self):
        """UrlFetchPolicy instances are immutable."""
        policy = load_url_fetch_policy()

        with pytest.raises(AttributeError):
            policy.timeout = 1  # type: ignore
