"""SystemDesk application lifecycle tools."""
# pylint: disable=protected-access

from typing import Annotated, Any

from pydantic import Field

from systemdesk_mcp import runtime
from systemdesk_mcp.common import ErrorCode, error_response, success_response
from systemdesk_mcp.mcp_app import mcp
from systemdesk_mcp.runtime import logged, on_com_thread


@mcp.tool(
    title="Start SystemDesk",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
    output_schema=None
)
@logged
@on_com_thread
def start_systemdesk(
) -> dict[str, Any]:
    """
    Start SystemDesk and establish a COM connection.

    If SystemDesk is already running, reconnects to the existing instance.
    Required by tools whose precondition says so.
    
    Precondition: None, may be called at any time.
    Returns prog_id, application_root_dir, and a message on success.

    Failure codes (error_type / error_code: condition):
    - permanent / WIN32COM_NOT_INSTALLED: win32com not installed
    - permanent / PROGID_NOT_REGISTERED: SystemDesk ProgID not registered
    - permanent / ACCESS_DENIED: access denied
    - transient / BLOCKED_BY_DIALOG: SystemDesk blocked by open dialog
    - transient / TIMEOUT: SystemDesk did not start in time (e.g. slow COM server start); call again
    - permanent / UNEXPECTED_ERROR: other failure while starting SystemDesk

    Hint: This tool does not provide a timeout parameter,
    because opening the COM connection has an inherent timeout.
    """
    try:
        import win32com.client # pylint: disable=import-outside-toplevel
    except ImportError:
        return error_response(
            "win32com is not installed. Install pywin32 to use this tool.",
            error_type="permanent",
            error_code=ErrorCode.WIN32COM_NOT_INSTALLED,
        )

    prog_id = "SystemDesk.Application"

    # Check if already connected
    if runtime._application is not None:
        try:
            root_dir = runtime._application.ApplicationRootDir
            return success_response({
                "prog_id": prog_id,
                "application_root_dir": root_dir,
                "message": "SystemDesk is already running. Reusing existing COM connection.",
            })
        except Exception:  # pylint: disable=broad-exception-caught
            runtime._application = None  # stale connection, reconnect below

    try:
        runtime._application = win32com.client.Dispatch(prog_id)
        runtime._application.BatchMode = True  # suppresses popups for automation
        root_dir = runtime._application.ApplicationRootDir
        return success_response({
            "prog_id": prog_id,
            "application_root_dir": root_dir,
            "message": "SystemDesk started and COM connection established.",
        })
    except Exception as exc:  # pylint: disable=broad-exception-caught
        exc_str = str(exc)
        runtime._application = None
        hresult = getattr(exc, "hresult", None)
        server_start_failed = isinstance(hresult, int) and (hresult & 0xFFFFFFFF) == 0x80080005  # CO_E_SERVER_EXEC_FAILURE

        if server_start_failed:
            message = (
                "SystemDesk did not start in time. "
                "Wait a few seconds and call start_systemdesk again."
            )
            error_type = "transient"
            error_code = ErrorCode.TIMEOUT
        elif "blocked" in exc_str.lower() or "rejected" in exc_str.lower():
            message = (
                "SystemDesk blocked the automation request. "
                "A modal dialog (e.g. license warning, unsaved project prompt) may be open in SystemDesk. "
                "Please close any open dialogs in SystemDesk and try again."
            )
            error_type = "transient"
            error_code = ErrorCode.BLOCKED_BY_DIALOG
        elif "class not registered" in exc_str.lower() or "invalid class string" in exc_str.lower():
            message = (
                f"SystemDesk is not installed or the ProgID '{prog_id}' is not registered. "
                "Verify the SystemDesk installation."
            )
            error_type = "permanent"
            error_code = ErrorCode.PROGID_NOT_REGISTERED
        elif "access" in exc_str.lower() or "permission" in exc_str.lower():
            message = (
                "Access denied when connecting to SystemDesk. "
                "Try running the MCP server with elevated privileges."
            )
            error_type = "permanent"
            error_code = ErrorCode.ACCESS_DENIED
        else:
            message = (
                "Failed to start SystemDesk. "
                "Ensure SystemDesk is installed and no blocking dialog is open."
            )
            error_type = "permanent"
            error_code = ErrorCode.UNEXPECTED_ERROR

        return error_response(message, error_type=error_type, error_code=error_code, details=exc_str)


@mcp.tool(
    title="Close SystemDesk",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": True,
        "openWorldHint": False,
    },
    output_schema=None
)
@logged
@on_com_thread
def close_systemdesk(
    save_project: Annotated[bool, Field(
        description=(
            "If true, the currently open project is saved before SystemDesk is closed. "
            "Example: true"
        ),
    )] = True,
) -> dict[str, Any]:
    """
    Quit SystemDesk and release the COM connection.

    Call only when SystemDesk should be closed; the connection may stay open otherwise.
    Optionally saves the open project before closing.
    Afterwards, tools whose precondition requires start_systemdesk need it to be called again.
    If SystemDesk is not running, this is a no-op and returns success.

    Precondition: None, may be called at any time.
    Returns a confirmation message on success.

    Failure codes (error_type / error_code: condition):
    - permanent / UNEXPECTED_ERROR: project save or Quit call failed (returns immediately)

    After an error, call `get_systemdesk_status` to check whether SystemDesk is reported
    as running and whether an open project has unsaved changes.
    """
    if runtime._application is None:
        return success_response({"message": "SystemDesk is not running."})

    try:
        app = runtime._application

        if save_project:
            try:
                active_project = app.ActiveProject
                if active_project is not None:
                    active_project.Save()
            except Exception as exc:  # pylint: disable=broad-exception-caught
                return error_response(
                    "Failed to save project before closing SystemDesk.",
                    error_type="permanent",
                    error_code=ErrorCode.UNEXPECTED_ERROR,
                    details=str(exc),
                )

        app.Quit()
        runtime._application = None
        return success_response({"message": "SystemDesk closed successfully."})

    except Exception as exc:  # pylint: disable=broad-exception-caught
        return error_response(
            "Failed to close SystemDesk.",
            error_type="permanent",
            error_code=ErrorCode.UNEXPECTED_ERROR,
            details=str(exc),
        )


@mcp.tool(
    title="Get SystemDesk Status",
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
    output_schema=None
)
@logged
@on_com_thread
def get_systemdesk_status() -> dict[str, Any]:
    """
    Return the status of the SystemDesk instance this server is connected to.

    Reports whether the server holds a COM connection to SystemDesk and whether a project
    is open in that instance. Querying SystemDesk without a connection is not supported:
    if start_systemdesk has not been called in this server process, running and project_open
    are false even if SystemDesk is running, e.g. started manually or before a server restart.
    This tool never starts SystemDesk or connects to it; call start_systemdesk to connect.

    Precondition: None, may be called at any time.
    Returns running (true only while connected), project_open, and optional project_name,
    project_file, and project_modified.

    Failure codes (error_type / error_code: condition): None
    """

    if runtime._application is None:
        return success_response(
            {
                "running": False,
                "project_open": False,
                "project_name": None,
                "project_file": None,
                "project_modified": None,
                "message": "SystemDesk is not running.",
            }
        )

    try:
        active_project = runtime._application.ActiveProject
        if active_project is None:
            return success_response(
                {
                    "running": True,
                    "project_open": False,
                    "project_name": None,
                    "project_file": None,
                    "project_modified": None,
                    "message": "SystemDesk is running and no project is open.",
                }
            )

        return success_response(
            {
                "running": True,
                "project_open": True,
                "project_name": active_project.Name,
                "project_file": active_project.Repository,
                "project_modified": active_project.IsModified,
                "message": "SystemDesk is running and a project is open.",
            }
        )
    except Exception:  # pylint: disable=broad-exception-caught
        # Stale COM proxy or process closed unexpectedly.
        runtime._application = None
        return success_response(
            {
                "running": False,
                "project_open": False,
                "project_name": None,
                "project_file": None,
                "project_modified": None,
                "message": "SystemDesk is not running.",
            }
        )
