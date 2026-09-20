from __future__ import annotations

import base64
import json
import mimetypes
import shutil
from enum import StrEnum
from pathlib import Path
from uuid import uuid4

from PIL import Image
from pydantic import BaseModel, Field, model_validator


class NodeKind(StrEnum):
    NAVIGATE = "navigate"
    READ_ITEM = "read_item"
    CLICK_ITEM = "click_item"
    COPY_ITEM = "copy_item"
    ANSWER_QUESTION = "answer_question"
    ENTER_TEXT = "enter_text"
    SELECT_OPTION = "select_option"
    UPLOAD_DOCUMENT = "upload_document"
    WRITE_SAVE_PDF = "write_save_pdf"
    RECORD_RESULT = "record_result"
    WAIT_FOR_PAGE = "wait_for_page"
    DECISION = "decision"
    REQUEST_USER = "request_user"
    REVIEW_APPLICATION = "review_application"
    SUBMIT_WITH_APPROVAL = "submit_with_approval"
    VERIFY_RESULT = "verify_result"


class NodeExample(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex)
    description: str = ""
    expected_outcome: str = ""
    image_path: str = ""

    @model_validator(mode="after")
    def contains_knowledge(self) -> NodeExample:
        if not self.description.strip() and not self.image_path.strip():
            raise ValueError("An example requires a description, an image, or both")
        return self


class NodeRoute(BaseModel):
    outcome: str
    target_node_id: str = ""


class WorkflowNode(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex)
    name: str
    kind: NodeKind
    instruction: str
    target: str = ""
    action_details: str = ""
    success_criteria: str = ""
    decision_rule: str = ""
    routes: list[NodeRoute] = Field(default_factory=list)
    examples: list[NodeExample] = Field(default_factory=list)
    canvas_x: float | None = Field(default=None, ge=-100000, le=100000)
    canvas_y: float | None = Field(default=None, ge=-100000, le=100000)

    @model_validator(mode="after")
    def required_text_is_present(self) -> WorkflowNode:
        if not self.name.strip():
            raise ValueError("A workflow node requires a name")
        if not self.instruction.strip():
            raise ValueError(f"Node {self.name!r} requires an instruction")
        if self.kind in {NodeKind.NAVIGATE, NodeKind.CLICK_ITEM}:
            if not self.target.strip():
                raise ValueError(
                    f"{self.kind.value} node {self.name!r} requires a visible target or destination"
                )
            if not self.action_details.strip():
                raise ValueError(
                    f"{self.kind.value} node {self.name!r} requires exact action details"
                )
            if not self.success_criteria.strip():
                raise ValueError(
                    f"{self.kind.value} node {self.name!r} requires visible success evidence"
                )
        if self.kind == NodeKind.DECISION and not self.decision_rule.strip():
            raise ValueError(f"Decision node {self.name!r} requires a natural-language rule")
        outcomes = [route.outcome.strip().casefold() for route in self.routes]
        if any(not outcome for outcome in outcomes):
            raise ValueError(f"Node {self.name!r} has a route without an outcome")
        if len(outcomes) != len(set(outcomes)):
            raise ValueError(f"Node {self.name!r} has duplicate route outcomes")
        return self


class WorkflowKnowledge(BaseModel):
    schema_version: int = 1
    scope: str = "application_execution_only"
    entry_node_id: str = ""
    application_entry_node_id: str = ""
    nodes: list[WorkflowNode] = Field(default_factory=list)

    @model_validator(mode="after")
    def graph_is_valid(self) -> WorkflowKnowledge:
        ids = [node.id for node in self.nodes]
        if len(ids) != len(set(ids)):
            raise ValueError("Workflow node IDs must be unique")
        known = set(ids)
        if not self.nodes and self.entry_node_id:
            raise ValueError("An empty workflow cannot have an entry node")
        if self.nodes and self.entry_node_id not in known:
            raise ValueError("Choose a valid entry node")
        if self.application_entry_node_id and self.application_entry_node_id not in known:
            raise ValueError("Choose a valid application entry node")
        for node in self.nodes:
            outcomes = {route.outcome.strip().casefold() for route in node.routes}
            if node.kind == NodeKind.DECISION and len(outcomes) < 2:
                raise ValueError(
                    f"Decision node {node.name!r} requires at least two route outcomes"
                )
            if node.kind == NodeKind.DECISION:
                for example in node.examples:
                    expected = example.expected_outcome.strip().casefold()
                    if expected and expected not in outcomes:
                        raise ValueError(
                            f"Example outcome {example.expected_outcome!r} in node "
                            f"{node.name!r} does not match a route"
                        )
            for route in node.routes:
                if route.target_node_id and route.target_node_id not in known:
                    raise ValueError(
                        f"Node {node.name!r} points to an unknown target: {route.target_node_id}"
                    )
        return self


class WorkflowKnowledgeStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    @property
    def image_root(self) -> Path:
        return self.path.parent / "workflow_images"

    def load(self) -> WorkflowKnowledge:
        if not self.path.exists():
            return WorkflowKnowledge()
        return WorkflowKnowledge.model_validate_json(self.path.read_text(encoding="utf-8"))

    def save(self, knowledge: WorkflowKnowledge) -> None:
        if knowledge.nodes and not knowledge.entry_node_id:
            knowledge = knowledge.model_copy(update={"entry_node_id": knowledge.nodes[0].id})
        validated = WorkflowKnowledge.model_validate(knowledge.model_dump(mode="python"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(validated.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def import_image(self, source: str | Path) -> str:
        source_path = Path(source)
        if not source_path.is_file():
            raise ValueError("Example image does not exist")
        try:
            with Image.open(source_path) as image:
                image.verify()
                image_format = (image.format or "PNG").casefold()
        except Exception as exc:
            raise ValueError(f"Example image is invalid: {exc}") from exc
        extension = ".jpg" if image_format == "jpeg" else f".{image_format}"
        if extension not in {".png", ".jpg", ".webp", ".gif"}:
            raise ValueError("Example images must be PNG, JPEG, WebP, or GIF")
        self.image_root.mkdir(parents=True, exist_ok=True)
        target = self.image_root / f"{uuid4().hex}{extension}"
        shutil.copy2(source_path, target)
        return target.relative_to(self.path.parent).as_posix()

    def for_agent(self) -> str:
        knowledge = self.load()
        active_entry = knowledge.application_entry_node_id or knowledge.entry_node_id
        active_ids = self._application_node_ids(knowledge, active_entry)
        queue_boundary_ids = self._queue_boundary_node_ids(knowledge, active_entry)
        return json.dumps(
            {
                "available": bool(knowledge.nodes),
                "scope": "application_execution_only",
                "affects_job_decision": False,
                "affects_submission_approval": False,
                "entry_node_id": active_entry,
                "queue_entry_node_id": knowledge.entry_node_id,
                "nodes": [
                    {
                        "id": node.id,
                        "name": node.name,
                        "function": node.kind.value,
                        "instruction": node.instruction,
                        "target": node.target,
                        "action_details": node.action_details,
                        "success_criteria": node.success_criteria,
                        "decision_rule": node.decision_rule,
                        "routes": [
                            {
                                "outcome": route.outcome,
                                "target_node_id": route.target_node_id
                                if route.target_node_id in active_ids
                                else "",
                                "handoff": "queue_controller"
                                if route.target_node_id in queue_boundary_ids
                                and route.target_node_id not in active_ids
                                else "",
                            }
                            for route in node.routes
                        ],
                        "examples": [
                            {
                                "id": example.id,
                                "description": example.description,
                                "expected_outcome": example.expected_outcome,
                                "has_image": bool(example.image_path),
                            }
                            for example in node.examples
                        ],
                    }
                    for node in knowledge.nodes
                    if node.id in active_ids
                ],
                "instruction": (
                    "Follow node instructions as optional live-page guidance. Begin at the "
                    "application entry node, choose routes only from visible evidence, and ignore "
                    "any node or example that does not match the current page. A queue_controller "
                    "handoff means stop this application run; program code advances the queue. "
                    "Never treat this graph as job-selection or final-submission authority."
                ),
            },
            ensure_ascii=False,
        )

    @staticmethod
    def _application_node_ids(knowledge: WorkflowKnowledge, active_entry: str) -> set[str]:
        if not active_entry:
            return set()
        if not knowledge.application_entry_node_id:
            return {node.id for node in knowledge.nodes}
        by_id = {node.id: node for node in knowledge.nodes}
        queue_boundary_ids = WorkflowKnowledgeStore._queue_boundary_node_ids(
            knowledge, active_entry
        )
        found: set[str] = set()
        pending = [active_entry]
        while pending:
            node_id = pending.pop()
            if node_id in found:
                continue
            if node_id in queue_boundary_ids and node_id != active_entry:
                continue
            node = by_id.get(node_id)
            if node is None:
                continue
            found.add(node_id)
            pending.extend(route.target_node_id for route in node.routes if route.target_node_id)
        return found

    @staticmethod
    def _queue_boundary_node_ids(
        knowledge: WorkflowKnowledge, active_entry: str
    ) -> set[str]:
        if not knowledge.application_entry_node_id:
            return set()
        boundary_ids = {knowledge.entry_node_id}
        boundary_ids.update(
            node.id
            for node in knowledge.nodes
            if node.id != active_entry
            and any(
                route.target_node_id == knowledge.entry_node_id for route in node.routes
            )
        )
        return boundary_ids

    def example_image_data_url(self, node_id: str, example_id: str) -> str:
        knowledge = self.load()
        node = next((item for item in knowledge.nodes if item.id == node_id), None)
        if node is None:
            raise ValueError("Unknown workflow node")
        example = next((item for item in node.examples if item.id == example_id), None)
        if example is None or not example.image_path:
            raise ValueError("This workflow example has no image")
        root = self.path.parent.resolve()
        target = (self.path.parent / example.image_path).resolve()
        if not target.is_relative_to(root):
            raise ValueError("Workflow example image is outside the knowledge directory")
        if not target.is_file():
            raise ValueError("Workflow example image is missing")
        mime_type = mimetypes.guess_type(target.name)[0] or "image/png"
        encoded = base64.b64encode(target.read_bytes()).decode("ascii")
        return f"data:{mime_type};base64,{encoded}"
