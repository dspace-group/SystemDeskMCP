"""Tests for lifecycle behavior."""
# pylint: disable=protected-access

from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from systemdesk_mcp import runtime
from systemdesk_mcp.tools import lifecycle
from tests.helpers import validate_args


def test_start_systemdesk_win32com_missing():
    # arrange
    runtime._application = None

    with patch.dict("sys.modules", {"win32com": None, "win32com.client": None}):
        # act
        result = lifecycle.start_systemdesk()

    # assert
    assert result["status"] == "error"
    assert result["error_type"] == "permanent"
    assert result["error_code"] == "WIN32COM_NOT_INSTALLED"


@pytest.mark.parametrize(
    "hresult",
    [0x80080005, 0x80080005 - 0x100000000],
)
def test_start_systemdesk_classifies_server_start_failure(hresult):
    # arrange
    runtime._application = None
    exc = RuntimeError("COM failure")
    setattr(exc, "hresult", hresult)

    with patch("win32com.client.Dispatch", side_effect=exc):
        # act
        result = lifecycle.start_systemdesk()

    # assert
    assert result["status"] == "error"
    assert result["error_type"] == "transient"
    assert result["error_code"] == "TIMEOUT"
    assert result["details"] == "COM failure"
    assert "call start_systemdesk again" in result["message"]
    assert runtime._application is None


def test_close_systemdesk_not_running_is_no_op():
    # arrange
    runtime._application = None

    # act
    result = lifecycle.close_systemdesk()

    # assert
    assert result["status"] == "success"
    assert result["message"] == "SystemDesk is not running."
    assert runtime._application is None


def test_get_systemdesk_status_not_running():
    # arrange
    runtime._application = None

    # act
    result = lifecycle.get_systemdesk_status()

    # assert
    assert result["status"] == "success"
    assert result["running"] is False
    assert result["project_open"] is False
    assert result["project_name"] is None
    assert result["project_file"] is None
    assert result["project_modified"] is None


def test_get_systemdesk_status_running_no_project(app):
    # arrange
    app.ActiveProject = None

    # act
    result = lifecycle.get_systemdesk_status()

    # assert
    assert result["status"] == "success"
    assert result["running"] is True
    assert result["project_open"] is False
    assert result["project_name"] is None
    assert result["project_file"] is None
    assert result["project_modified"] is None


@pytest.mark.parametrize("is_modified", [True, False])
def test_get_systemdesk_status_running_with_project(app, is_modified):
    # arrange
    active_project = MagicMock()
    active_project.Name = "MyProject"
    active_project.Repository = r"C:\Projects\MyProject\MyProject.sdp"
    active_project.IsModified = is_modified
    app.ActiveProject = active_project

    # act
    result = lifecycle.get_systemdesk_status()

    # assert
    assert result["status"] == "success"
    assert result["running"] is True
    assert result["project_open"] is True
    assert result["project_name"] == "MyProject"
    assert result["project_file"] == r"C:\Projects\MyProject\MyProject.sdp"
    assert result["project_modified"] is is_modified


def test_close_systemdesk_without_save(app):
    # act
    result = lifecycle.close_systemdesk(save_project=False)

    # assert
    assert result["status"] == "success"
    assert "closed successfully" in result["message"].lower()
    app.ActiveProject.Save.assert_not_called()
    app.Quit.assert_called_once()
    assert runtime._application is None


def test_close_systemdesk_with_save(app):
    # arrange
    active_project = MagicMock()
    app.ActiveProject = active_project

    # act
    result = lifecycle.close_systemdesk(save_project=True)

    # assert
    assert result["status"] == "success"
    assert "closed successfully" in result["message"].lower()
    active_project.Save.assert_called_once()
    app.Quit.assert_called_once()
    assert runtime._application is None


def test_unknown_argument_rejected_by_schema():
    with pytest.raises(ValidationError):
        validate_args(lifecycle.close_systemdesk, save_projct=False)
