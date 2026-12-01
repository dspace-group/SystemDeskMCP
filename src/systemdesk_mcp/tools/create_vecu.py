"""V-ECU resolution and creation tools."""

import json
from typing import Annotated, Any, Literal, Optional

from pydantic import Field

from systemdesk_mcp.common import (
    AutosarElementPath,
    AutosarShortName,
    ErrorCode,
    PermanentError,
    TimeoutSeconds,
    error_response,
    success_response,
)
from systemdesk_mcp.mcp_app import mcp
from systemdesk_mcp.runtime import get_active_project, get_app, logged, on_com_thread
from systemdesk_mcp.tools.autosar_composition import resolve_component

_FALLBACK_COMPONENT_TYPES = (
    "COMPOSITION-SW-COMPONENT-TYPE",
    "APPLICATION-SW-COMPONENT-TYPE",
    "SENSOR-ACTUATOR-SW-COMPONENT-TYPE",
)


def _find_sw_component(active_project, component_path):
    """Return the SW component at component_path, else the first one of the fallback types."""
    if component_path:
        return resolve_component(active_project, component_path)

    for type_name in _FALLBACK_COMPONENT_TYPES:
        components = active_project.FindChildElements(type_name)
        if components:
            return components[0]

    raise PermanentError(
        "No suitable SW component type was found in the active project.",
        error_code=ErrorCode.AUTOSAR_ELEMENT_NOT_FOUND)


def _collect_vecu_creation_messages() -> list[dict[str, Any]]:
    """Collect recent SystemDesk message entries related to V-ECU creation failures."""
    app = get_app()
    collected: list[dict[str, Any]] = []

    for message in reversed(app.Messages.Elements):
        error_messages = message.ErrorMessages
        if error_messages is None or error_messages.Count == 0:
            continue

        for index in range(error_messages.Count):
            item = error_messages.Elements[index]
            collected.append({
                "MessageIdentifier": item.MessageIdentifier,
                "MessageText": item.MessageText,
            })

        if collected:
            return collected

    return collected




def _create_vecu_options(rswc_type, vecu_name, system_name, settings: dict[str, Any]):
    """Return fresh V-ECU creation options for rswc_type with the given settings applied."""
    v_ecu_options = rswc_type.GetNewCreateVEcuOptions()
    if vecu_name is not None and v_ecu_options.Ecu:
        prefix, _, _ = v_ecu_options.Ecu.rpartition("/")
        v_ecu_options.Ecu = prefix + "/" + vecu_name if prefix else vecu_name
    if system_name is not None:
        v_ecu_options.SystemName = system_name
    for attribute, value in settings.items():
        if value is not None:
            setattr(v_ecu_options, attribute, value)
    return v_ecu_options


def _read_new_vecu_options(v_ecu_options) -> dict[str, Any]:
    """Return the options SystemDesk uses to create the new V-ECU, keyed by tool parameter name.

    Includes the defaults saved in SystemDesk for the options the caller did not set.
    """
    return {
        "predefined_ecu_configuration": v_ecu_options.PredefinedEcuConfiguration,
        "generate_dap_for_atomic_ports": v_ecu_options.GenerateDapForAtomicPorts,
        "generate_dap_for_root_composition_ports": v_ecu_options.GenerateDapForRootCompositionPorts,
        "create_runnable_mapping": v_ecu_options.CreateRunnableMapping,
        "rte_calibration_support": v_ecu_options.RteCalibrationSupport,
        "rte_simulation_logging": v_ecu_options.RteSimulationLogging,
        "rte_measurement_support": v_ecu_options.RteMeasurementSupport,
        "auto_configure_and_generate": v_ecu_options.AutoConfigureAndGenerate,
    }


def _find_vecu(active_project, vecu_name, reuse_existing_vecu):
    """Return the V-ECU named vecu_name, else the first V-ECU if reuse is requested, or None."""
    if vecu_name:
        try:
            return active_project.VEcus.Item(vecu_name)
        except Exception:  # pylint: disable=broad-exception-caught
            return None
    if not reuse_existing_vecu:
        return None
    existing_vecus = active_project.VEcus.Elements
    return existing_vecus[0] if existing_vecus else None


def _vecu_response(v_ecu_obj: Any) -> dict[str, Any]:
    system = v_ecu_obj.System
    ecu_configuration = v_ecu_obj.EcuConfiguration
    return {
        "vecu_name": v_ecu_obj.Name,
        "system_path": system.AUTOSARPathName if system is not None else None,
        "ecu_configuration": ecu_configuration.Name if ecu_configuration is not None else None,
    }


@mcp.tool(
    title="Get or Create V-ECU",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
    output_schema=None
)
@logged
@on_com_thread
def get_or_create_vecu(  # pylint: disable=too-many-arguments,too-many-positional-arguments,too-many-locals
    vecu_name: Annotated[Optional[AutosarShortName], Field(
        description=(
            "AUTOSAR short name of the V-ECU to reuse if it exists, otherwise of the V-ECU to create. "
            "If omitted, a new V-ECU with the SystemDesk default name is created "
            "(see reuse_existing_vecu). Example: 'MyVEcu'"
        ),
    )] = None,
    reuse_existing_vecu: Annotated[bool, Field(
        description=(
            "Only relevant if vecu_name is omitted. Set to true only if the user explicitly asks to use "
            "an existing V-ECU; the first V-ECU in the project is then reused. Example: false"
        ),
    )] = False,
    component_path: Annotated[Optional[AutosarElementPath], Field(
        description=(
            "Absolute AUTOSAR path of the SwComponentType to create the V-ECU from, e.g. a composition "
            "created by create_composition. Defaults to the first composition, else the first application, "
            "else the first sensor-actuator SW component type in the project. "
            "Ignored when an existing V-ECU is reused. Example: '/SWA/MyComposition'"
        ),
    )] = None,
    system_name: Annotated[Optional[AutosarShortName], Field(
        description=(
            "AUTOSAR short name of the system to create. Ignored when an existing V-ECU is reused. "
            "Example: 'MySystem'"
        ),
    )] = None,
    predefined_ecu_configuration: Annotated[Literal[
        "Default ECU Configuration for V-ECU FMUs (FMI 2.0)",
        "Default ECU Configuration for V-ECU FMUs with Any Network (FMI 2.0)",
        "Default ECU Configuration for V-ECU FMUs with CAN Driver (FMI 2.0)",
        "Default ECU Configuration for V-ECU FMUs (FMI 3.0)",
        "Default ECU Configuration for V-ECU FMUs with Any Network (FMI 3.0)",
        "Default ECU Configuration for V-ECU FMUs with CAN Driver (FMI 3.0)",
        "Default ECU Configuration for V-ECU FMUs with CAN Driver (FMI 3.0 with FMI-LS-BUS)",
    ], Field(
        description=(
            "Exact name of the predefined ECU configuration. If the user made a typo or only described "
            "what they want (e.g. with/without network, FMI 2/3), choose the closest matching value. "
            "Ignored when an existing V-ECU is reused. Example: 'Default ECU Configuration for V-ECU FMUs (FMI 3.0)'"
        ),
    )] = "Default ECU Configuration for V-ECU FMUs (FMI 3.0)",
    generate_dap_for_atomic_ports: Annotated[Optional[bool], Field(
        description=(
            "Automatically create data access points (DAPs) for the unconnected atomic port interface "
            "elements of the V-ECU. This creates RTE intervention points and services with 'dap' access "
            "(see configure_rte_interventions). Set to false if the V-ECU must be created without RTE "
            "interventions. Omit (null) to keep the default saved in SystemDesk, which may be enabled. "
            "Ignored when an existing V-ECU is reused. Example: false"
        ),
    )] = None,
    generate_dap_for_root_composition_ports: Annotated[Optional[bool], Field(
        description=(
            "Automatically create data access points (DAPs) for the delegation ports of the root "
            "composition, so the external communication of the V-ECU (all unconnected ports of inner "
            "compositions and the root composition) can be accessed via RTE interventions. This creates "
            "RTE intervention points and services with 'dap' access (see configure_rte_interventions). "
            "Set to false if the V-ECU must be created without RTE interventions. Omit (null) to keep "
            "the default saved in SystemDesk, which may be enabled. "
            "Ignored when an existing V-ECU is reused. Example: false"
        ),
    )] = None,
    create_runnable_mapping: Annotated[bool, Field(
        description=(
            "Create the runnable mapping of the new V-ECU. Defaults to true. "
            "Ignored when an existing V-ECU is reused. Example: true"
        ),
    )] = True,
    rte_calibration_support: Annotated[Optional[Literal["INITIALIZED_RAM", "NONE", "OFFLINE"]], Field(
        description=(
            "RTE calibration support. 'INITIALIZED_RAM': values can be changed at run time "
            "(software support necessary). 'NONE': no calibration support. "
            "'OFFLINE': values can be changed in the HEX file and flashed to the ECU. "
            "Ignored when an existing V-ECU is reused. Example: 'NONE'"
        ),
    )] = None,
    rte_simulation_logging: Annotated[Optional[Literal["NONE", "SIMULATION"]], Field(
        description=(
            "RTE simulation logging. 'NONE': only variables with measurement access specified in the "
            "software architecture can be measured in a simulation. 'SIMULATION': global variables are "
            "generated for all data elements, inter-runnable variables and operation arguments, so all "
            "of them can be measured in a simulation. Ignored when an existing V-ECU is reused. "
            "Example: 'SIMULATION'"
        ),
    )] = None,
    rte_measurement_support: Annotated[Optional[bool], Field(
        description="Enable RTE measurement support. Ignored when an existing V-ECU is reused. Example: true",
    )] = None,
    auto_configure_and_generate: Annotated[bool, Field(
        description=(
            "Automatically configure and generate the V-ECU implementation (validation, module "
            "configuration, BSW generation, and code generation) of the newly created V-ECU. "
            "Ignored when an existing V-ECU is reused, so generated content of an existing V-ECU is "
            "never overwritten; use generate_vecu_bsw for that. Example: false"
        ),
    )] = False,
    timeout: Annotated[TimeoutSeconds, Field(  # pylint: disable=unused-argument  # used by @on_com_thread
        description="Maximum number of seconds to wait for V-ECU lookup/creation to complete. Example: 240",
    )] = 240,
) -> dict[str, Any]:
    """
    Resolve the V-ECU to work with: reuse an existing one or create a new one.

    Reuse: vecu_name if it exists. Without vecu_name, the first V-ECU in the project is reused
    only if reuse_existing_vecu is true.
    Creation (no V-ECU reused): from component_path if given, else the first composition,
    application, or sensor-actuator SW component type (in this order). The new V-ECU is named
    vecu_name if given.
    Creation-only options: component_path, system_name, predefined_ecu_configuration,
    generate_dap_for_atomic_ports, generate_dap_for_root_composition_ports, create_runnable_mapping,
    rte_calibration_support, rte_simulation_logging, rte_measurement_support and
    auto_configure_and_generate. They are ignored when an existing V-ECU is reused, so a reused
    V-ECU is returned unchanged (no generation is run on it). Options left unset keep the
    defaults saved in SystemDesk, except for options with non-null default values;
    check creation_options in the response for the values used.
    Creation is additive: SystemDesk creates the V-ECU elements in a new package and never
    overwrites existing elements, even if system_name or vecu_name clash with existing names.
    Repeated calls: with vecu_name, later calls reuse the V-ECU created by the first call.
    Without vecu_name and with reuse_existing_vecu false, each call creates a new V-ECU.

    Preconditions: start_systemdesk must be called first; a project must be open.
    Returns the resolved V-ECU name, system path, ECU configuration name, and whether it was newly created;
    on creation also the component_path the V-ECU was created from and creation_options, the
    creation option values used (keyed by parameter name), including the defaults saved in
    SystemDesk for options left unset.

    Failure codes (error_type / error_code: condition):
    - permanent / SYSTEMDESK_NOT_RUNNING: start_systemdesk not called
    - permanent / NO_PROJECT_OPEN: no project currently open
    - permanent / AUTOSAR_ELEMENT_NOT_FOUND: component_path does not exist, or no component_path
      given and no suitable SW component found (when creation is needed)
    - permanent / AMBIGUOUS_AUTOSAR_PATH: component_path resolves to multiple elements
    - permanent / INVALID_AUTOSAR_ELEMENT_TYPE: component_path is not a SwComponentType
    - permanent / SYSTEMDESK_OPERATION_FAILED: SystemDesk rejected the V-ECU creation (see details)
    - transient / TIMEOUT: V-ECU lookup or creation timed out
    - permanent / UNEXPECTED_ERROR: V-ECU lookup or creation call failed
    """
    try:
        active_project = get_active_project()

        v_ecu = _find_vecu(active_project, vecu_name, reuse_existing_vecu)
        if v_ecu is not None:
            return success_response({
                **_vecu_response(v_ecu),
                "created": False,
                "message": f"Reusing existing V-ECU '{v_ecu.Name}'.",
            })

        rswc_type = _find_sw_component(active_project, component_path)
        v_ecu_options = _create_vecu_options(rswc_type, vecu_name, system_name, {
            "PredefinedEcuConfiguration": predefined_ecu_configuration,
            "GenerateDapForAtomicPorts": generate_dap_for_atomic_ports,
            "GenerateDapForRootCompositionPorts": generate_dap_for_root_composition_ports,
            "CreateRunnableMapping": create_runnable_mapping,
            "RteCalibrationSupport": rte_calibration_support,
            "RteSimulationLogging": rte_simulation_logging,
            "RteMeasurementSupport": rte_measurement_support,
            "AutoConfigureAndGenerate": auto_configure_and_generate,
        })
        new_vecu_options = _read_new_vecu_options(v_ecu_options)

        v_ecu = rswc_type.CreateVEcu(v_ecu_options)
        if v_ecu is None:
            collected = _collect_vecu_creation_messages()
            return error_response(
                "V-ECU creation failed. SystemDesk reported the following issue(s):",
                error_type="permanent",
                error_code=ErrorCode.SYSTEMDESK_OPERATION_FAILED,
                details=json.dumps(collected, default=str) if collected else None,
            )

        return success_response({
            **_vecu_response(v_ecu),
            "created": True,
            "component_path": rswc_type.AUTOSARPathName,
            "creation_options": new_vecu_options,
            "message": "V-ECU created successfully.",
        })

    except PermanentError as exc:
        return error_response(str(exc), error_type="permanent", error_code=exc.error_code)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        return error_response(
            "Failed to get or create the V-ECU.",
            error_type="permanent",
            error_code=ErrorCode.UNEXPECTED_ERROR,
            details=str(exc),
        )
