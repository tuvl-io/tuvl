"""Validator rules for the ``parallel`` engine: V040 (read-only branches), V041 (inputs and outputs), V042."""

from __future__ import annotations

from typing import Any

from tuvl.contract.schema import WorkflowDocument
from tuvl_insight.validate import Catalog, validate_workflow


def get(name: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": name,
        "engine": "tool",
        "inputs": {"key": "str"},
        "outputs": {name: "int"},
        "tool": {"use": "http", "method": "GET", "url": f"https://x.test/{name}/{{{{ key }}}}"},
        **extra,
    }


def step(
    branches: list[dict[str, Any]] | None = None,
    outputs: dict[str, str] | None = None,
    inputs: dict[str, str] | None = None,
    on_error: str = "fail",
    **agent: Any,
) -> dict[str, Any]:
    branches = branches or [get("crm"), get("kb")]
    return {
        "id": "gather",
        "description": "Look it up",
        "engine": "parallel",
        "inputs": inputs or {"key": "str"},
        "outputs": outputs or {"crm": "int", "kb": "int"},
        "parallel": {"branches": branches, "on_error": on_error},
        "routes": {"default": "END", "error": "END.failed"},
        **agent,
    }


def doc(agent: dict[str, Any] | None = None, **spec: Any) -> WorkflowDocument:
    return WorkflowDocument.model_validate(
        {
            "kind": "Workflow",
            "version": "tuvl/v2",
            "metadata": {"name": "gather_all"},
            "spec": {
                "trigger": {"input": {"key": "str"}},
                "agents": [agent or step()],
                "outputs": {"default": {"body": "{{ crm }}"}, "failed": {"status": 500}},
                **spec,
            },
        }
    )


def codes(d: WorkflowDocument) -> set[str]:
    report = validate_workflow(d, Catalog())
    return {x.code for x in report.diagnostics if x.severity == "error"}


def messages(d: WorkflowDocument, code: str) -> str:
    report = validate_workflow(d, Catalog())
    return " | ".join(x.message for x in report.diagnostics if x.code == code)


def test_a_valid_parallel_step_is_clean() -> None:
    report = validate_workflow(doc(), Catalog())
    assert report.diagnostics == [], [(d.code, d.message) for d in report.diagnostics]


def test_branches_only_read() -> None:
    write = get("crm", tool={"use": "http", "method": "POST", "url": "https://x.test/a"})
    assert "V040" in codes(doc(step([write, get("kb")])))
    assert "only read" in messages(doc(step([write, get("kb")])), "V040")
    mcp = get("crm", tool={"use": "mcp", "server": "artifact://crm@1", "name": "find"})
    assert "V040" in codes(doc(step([mcp, get("kb")])))
    code_write = {
        "id": "crm",
        "engine": "code",
        "inputs": {"key": "str"},
        "outputs": {"crm": "int"},
        "code": {"run": "lookup_crm"},
    }
    assert "V040" in codes(doc(step([code_write, get("kb")])))  # a code agent defaults to write
    assert "V040" not in codes(doc(step([{**code_write, "effect": "read"}, get("kb")])))


def test_a_branch_input_must_come_from_the_step() -> None:
    other = get("crm", inputs={"customer": "str"})
    assert "V041" in codes(doc(step([other, get("kb")])))
    assert "does not take" in messages(doc(step([other, get("kb")])), "V041")
    wrong_type = get("crm", inputs={"key": "int"})
    assert "V007" in codes(doc(step([wrong_type, get("kb")])))


def test_the_steps_outputs_are_exactly_the_branches() -> None:
    twice = get("kb", outputs={"crm": "int"})
    assert "produced by both" in messages(doc(step([get("crm"), twice])), "V041")
    assert "does not declare it" in messages(doc(step(outputs={"crm": "int"})), "V041")
    assert "not produced by any branch" in messages(
        doc(step(outputs={"crm": "int", "kb": "int", "ghost": "int"})), "V041"
    )
    assert "V007" in codes(doc(step(outputs={"crm": "str", "kb": "int"})))


def test_collect_needs_optional_outputs() -> None:
    assert "declare it optional" in messages(doc(step(on_error="collect")), "V041")
    ok = step(on_error="collect", outputs={"crm": "int?", "kb": "int?"})
    assert "V041" not in codes(doc(ok))


def test_not_under_a_per_run_transaction() -> None:
    assert "V042" in codes(doc(transaction="per_run"))
    assert "V042" not in codes(doc(transaction="per_agent"))


def test_the_steps_worst_case_is_the_sum_of_its_branches() -> None:
    llm = {
        "id": "gist",
        "engine": "llm",
        "inputs": {"key": "str"},
        "outputs": {"gist": "str"},
        "llm": {"model": "m", "prompt": "Say hi about {{ key }}"},
        "budget": {"max_tokens": 700, "timeout": "30s"},
    }
    other = {
        **llm,
        "id": "alt",
        "outputs": {"alt": "str"},
        "budget": {"max_tokens": 300, "timeout": "30s"},
    }
    agent = step([llm, other], outputs={"gist": "str", "alt": "str"})
    report = validate_workflow(doc(agent), Catalog())
    assert report.profile is not None and report.profile.worst_case_tokens == 1000


def test_codegen_sees_the_code_branches() -> None:
    from tuvl_insight.codegen.schemas import class_base

    code = {
        "id": "crm",
        "engine": "code",
        "effect": "read",
        "inputs": {"key": "str"},
        "outputs": {"crm": "int"},
        "code": {"run": "lookup_crm"},
    }
    d = doc(step([code, get("kb")]))
    assert [a.id for a in d.spec.all_agents()] == ["gather", "crm", "kb"]
    assert ("gather_all", "crm") in class_base({"gather_all": d})


SECRET = {
    "kind": "ModelDefinition",
    "version": "v1",
    "metadata": {"name": "Secret"},
    "spec": {
        "tablename": "secrets",
        "fields": [
            {"name": "id", "type": "uuid", "primary_key": True, "input": False},
            {"name": "token", "type": "string", "secure": True},
        ],
    },
}


def talk(**extra: Any) -> dict[str, Any]:
    return {
        "id": "talk",
        "engine": "llm",
        "inputs": {"s": "Secret"},
        "outputs": {"answer": "str"},
        "llm": {"model": "m", "prompt": "Summarise {{ s.token }}"},
        **extra,
    }


def findings(d: WorkflowDocument) -> list[tuple[str, str, tuple[Any, ...]]]:
    catalog = Catalog()
    catalog.add_model(SECRET)
    report = validate_workflow(d, catalog)
    return [(x.code, x.severity, tuple(x.loc)) for x in report.diagnostics]


def test_the_agent_rules_hold_for_a_branch() -> None:
    peek = get("crm", compensate="nowhere")
    agent = step(
        [peek, talk()],
        inputs={"key": "str", "s": "Secret"},
        outputs={"crm": "int", "answer": "str"},
    )
    found = findings(doc(agent, trigger={"input": {"key": "str", "s": "Secret"}}))
    branch = ("spec", "agents", 0, "parallel", "branches")
    assert ("V011", "error", (*branch, 1, "budget")) in found  # no max_tokens, no timeout
    assert ("V020", "error", (*branch, 1, "inputs", "s")) in found  # a secure field to a model
    assert ("V003", "error", (*branch, 0, "compensate")) in found


def test_a_finding_inside_a_branch_has_a_location_instead_of_a_crash() -> None:
    budget = {"max_tokens": 100, "timeout": "30s"}
    memory = talk(
        inputs={"key": "str"},
        llm={
            "model": "m",
            "prompt": "hi {{ key }}",
            "memory": {"collection": "notes", "key": "key"},
        },
        budget=budget,
    )
    agent = step([get("crm"), memory], outputs={"crm": "int", "answer": "str"})
    public = {"http": {"path": "/x", "method": "POST", "public": True}, "input": {"key": "str"}}
    found = findings(doc(agent, trigger=public))
    branch = ("spec", "agents", 0, "parallel", "branches", 1)
    assert ("V043", "error", (*branch, "llm", "memory", "key")) in found
    unknown = {**get("kb"), "outputs": {"kb": "Nowhere"}}
    found = findings(doc(step([get("crm"), unknown], outputs={"crm": "int", "kb": "Nowhere"})))
    assert (
        "V018",
        "error",
        ("spec", "agents", 0, "parallel", "branches", 1, "outputs", "kb"),
    ) in found


def test_a_branch_with_the_id_of_another_agent_is_reported_at_the_branch() -> None:
    other = {
        "id": "crm",
        "description": "later",
        "engine": "tool",
        "inputs": {"key": "str"},
        "tool": {"use": "http", "method": "GET", "url": "https://x.test/{{ key }}"},
        "routes": {"default": "END"},
    }
    agent = step(
        [get("crm", budget={"max_iterations": 3}), get("kb")],
        routes={"default": "crm", "error": "END.failed"},
    )
    d = WorkflowDocument.model_validate(
        {
            "kind": "Workflow",
            "version": "tuvl/v2",
            "metadata": {"name": "gather_all"},
            "spec": {
                "trigger": {"input": {"key": "str"}},
                "agents": [agent, other],
                "outputs": {"default": {"body": "{{ crm }}"}, "failed": {"status": 500}},
            },
        }
    )
    warned = [tuple(x.loc) for x in validate_workflow(d, Catalog()).diagnostics if x.code == "V011"]
    assert warned == [("spec", "agents", 0, "parallel", "branches", 0, "budget", "max_iterations")]
