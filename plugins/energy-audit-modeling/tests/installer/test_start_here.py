"""START-HERE.html: the setup page a non-developer follows. Two steps, then the user talks to Claude."""
import pathlib
import re

PLUGIN = pathlib.Path(__file__).resolve().parents[2]
PAGE = PLUGIN / "installer" / "START-HERE.html"


def text():
    return " ".join(re.sub(r"<[^>]+>", "", PAGE.read_text(encoding="utf-8")).split())


def section(title):
    html = PAGE.read_text(encoding="utf-8")
    start = html.index(title)
    end = html.find("<h2>", start + 1)
    return " ".join(re.sub(r"<[^>]+>", "", html[start:end if end > 0 else None]).split()).replace("&gt;", ">")


def numbered_steps():
    return re.findall(r"<h2>(\d+)\. ", PAGE.read_text(encoding="utf-8"))


def test_there_are_exactly_two_numbered_steps():
    assert numbered_steps() == ["1", "2"]


def test_step_1_is_it_running_install_bat_as_administrator_for_openstudio():
    s = section("1. IT installs OpenStudio Application 1.11")
    assert "Run as administrator" in s and "install.bat" in s and "license" in s


def test_step_2_is_one_double_click_and_installs_into_claude_code():
    s = section("2. Double-click install.bat yourself")
    assert "Double-click" in s and "Claude Code" in s and "ceg-local" in s
    assert "OK Plugin in Claude Code" in s


def test_no_customize_upload_step_remains():
    t = text().replace("&gt;", ">")
    assert "Upload plugin" not in t and "Add > Upload" not in t
    assert "don't upload the plugin in Customize" in t


def test_then_the_user_says_set_up_this_project_in_a_new_code_session():
    s = section("Then tell Claude")
    assert "Code tab" in s and "new session" in s and "Set up this project" in s


def test_code_tab_only_and_not_cowork():
    t = text()
    assert "Code tab" in t and "Cowork is not supported" in t


def test_checks_ask_for_the_skills_and_get_server_status():
    s = section("Checks and troubleshooting")
    assert "setting-up-a-project" in s and "get_server_status" in s


def test_paste_lines_fallback_is_explained():
    assert "/plugin" in section("Checks and troubleshooting")


def test_tray_quit_is_only_a_fallback_with_its_reason():
    """The installed copy runs an absolute python, so a fresh Python install needs no restart. The tray quit stays
    only for a copy from elsewhere (bare python on PATH) and for a window that didn't reload its plugin list."""
    s = section("Checks and troubleshooting")
    assert "tray" in s and "PATH" in s and "somewhere other than" in s
    for title in ("1. IT installs", "2. Double-click", "Then tell Claude"):
        assert "tray" not in section(title)


def test_nlr_key_belongs_to_the_weather_bundle_and_the_user():
    """AMY weather moved to the weather bundle (0.5.0): this plugin needs no key, and that bundle asks for the user's own."""
    t = " ".join(text().split())
    assert "this plugin doesn't need one" in t and "weather bundle" in t and "your own key" in t
    assert "ask Mat" not in t and "team's NREL key" not in t


def test_docker_route_is_a_short_optional_note():
    s = section("Optional: the Docker route")
    assert "--with-docker" in s and len(s) < 600
