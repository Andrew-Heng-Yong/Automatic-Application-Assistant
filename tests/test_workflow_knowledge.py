import json

import pytest
from PIL import Image
from pydantic import ValidationError

from backend.workflow_knowledge import (
    NodeExample,
    NodeKind,
    NodeRoute,
    WorkflowKnowledge,
    WorkflowKnowledgeStore,
    WorkflowNode,
)


def _node(name: str, kind: NodeKind, instruction: str, **kwargs) -> WorkflowNode:
    return WorkflowNode(name=name, kind=kind, instruction=instruction, **kwargs)


def test_workflow_round_trip_supports_routes_and_many_examples(tmp_path):
    store = WorkflowKnowledgeStore(tmp_path / "workflow.json")
    review = _node(
        "Review",
        NodeKind.REVIEW_APPLICATION,
        "Review every visible field before proceeding.",
        examples=[
            NodeExample(description="No unanswered required fields remain."),
            NodeExample(description="The resume name matches the selected document."),
        ],
    )
    decision = _node(
        "Required fields complete?",
        NodeKind.DECISION,
        "Inspect required fields and visible validation errors.",
        decision_rule="Use complete only when every required field is filled and valid.",
        routes=[
            NodeRoute(outcome="complete", target_node_id=review.id),
            NodeRoute(outcome="incomplete"),
        ],
        examples=[
            NodeExample(
                description="A red required-field warning is visible.",
                expected_outcome="incomplete",
            )
        ],
        canvas_x=420.0,
        canvas_y=135.0,
    )
    knowledge = WorkflowKnowledge(entry_node_id=decision.id, nodes=[decision, review])

    store.save(knowledge)

    loaded = store.load()
    assert loaded == knowledge
    assert loaded.nodes[0].canvas_x == 420.0
    assert loaded.nodes[0].canvas_y == 135.0
    payload = json.loads(store.for_agent())
    assert payload["available"] is True
    assert payload["scope"] == "application_execution_only"
    assert payload["affects_job_decision"] is False
    assert payload["affects_submission_approval"] is False
    assert len(payload["nodes"][1]["examples"]) == 2


def test_image_examples_are_local_and_exposed_without_leaking_paths(tmp_path):
    source = tmp_path / "source.png"
    Image.new("RGB", (4, 4), "blue").save(source)
    store = WorkflowKnowledgeStore(tmp_path / "knowledge" / "workflow.json")
    relative_path = store.import_image(source)
    node = _node(
        "Upload resume",
        NodeKind.UPLOAD_DOCUMENT,
        "Attach the authorized resume in the visible file picker.",
        examples=[NodeExample(description="Resume upload control", image_path=relative_path)],
    )
    store.save(WorkflowKnowledge(entry_node_id=node.id, nodes=[node]))

    payload = store.for_agent()
    assert relative_path not in payload
    assert json.loads(payload)["nodes"][0]["examples"][0]["has_image"] is True
    assert store.example_image_data_url(node.id, node.examples[0].id).startswith(
        "data:image/png;base64,"
    )


def test_invalid_graph_and_decision_examples_are_rejected():
    with pytest.raises(ValidationError, match="visible target or destination"):
        WorkflowNode(
            name="Vague click",
            kind=NodeKind.CLICK_ITEM,
            instruction="Click the button.",
        )

    with pytest.raises(ValidationError, match="at least two route outcomes"):
        WorkflowKnowledge(
            entry_node_id="decision",
            nodes=[
                WorkflowNode(
                    id="decision",
                    name="Decision",
                    kind=NodeKind.DECISION,
                    instruction="Decide from visible evidence.",
                    decision_rule="Choose yes or no.",
                    routes=[NodeRoute(outcome="yes")],
                )
            ],
        )

    with pytest.raises(ValidationError, match="does not match a route"):
        WorkflowKnowledge(
            entry_node_id="decision",
            nodes=[
                WorkflowNode(
                    id="decision",
                    name="Decision",
                    kind=NodeKind.DECISION,
                    instruction="Decide from visible evidence.",
                    decision_rule="Choose yes or no.",
                    routes=[NodeRoute(outcome="yes"), NodeRoute(outcome="no")],
                    examples=[NodeExample(description="Maybe", expected_outcome="unknown")],
                )
            ],
        )

    with pytest.raises(ValidationError, match="unknown target"):
        WorkflowKnowledge(
            entry_node_id="read",
            nodes=[
                WorkflowNode(
                    id="read",
                    name="Read",
                    kind=NodeKind.READ_ITEM,
                    instruction="Read the visible label.",
                    routes=[NodeRoute(outcome="next", target_node_id="missing")],
                )
            ],
        )


def test_catalog_includes_document_and_application_safety_nodes():
    assert {
        NodeKind.WRITE_SAVE_PDF,
        NodeKind.RECORD_RESULT,
        NodeKind.ANSWER_QUESTION,
        NodeKind.UPLOAD_DOCUMENT,
        NodeKind.REQUEST_USER,
        NodeKind.REVIEW_APPLICATION,
        NodeKind.SUBMIT_WITH_APPROVAL,
        NodeKind.VERIFY_RESULT,
    } <= set(NodeKind)


def test_application_agent_starts_at_application_entry_and_hands_queue_back(tmp_path):
    store = WorkflowKnowledgeStore(tmp_path / "workflow.json")
    queue_entry = _node("Read title", NodeKind.READ_ITEM, "Read one title.")
    next_listing = _node(
        "Next listing",
        NodeKind.NAVIGATE,
        "Move to the next listing.",
        target="The next unprocessed job-title row.",
        action_details="Return to the queue and move to the next row.",
        success_criteria="A different unprocessed title is visible.",
        routes=[NodeRoute(outcome="next", target_node_id=queue_entry.id)],
    )
    verify = _node(
        "Verify submission",
        NodeKind.VERIFY_RESULT,
        "Verify visible confirmation.",
        routes=[NodeRoute(outcome="confirmed", target_node_id=next_listing.id)],
    )
    prepare = _node(
        "Prepare application",
        NodeKind.NAVIGATE,
        "Open the authorized application.",
        target="The authorized job's application form.",
        action_details="Use the visible Apply action for the authorized job.",
        success_criteria="The matching application form is visible.",
        routes=[NodeRoute(outcome="prepared", target_node_id=verify.id)],
    )
    store.save(
        WorkflowKnowledge(
            entry_node_id=queue_entry.id,
            application_entry_node_id=prepare.id,
            nodes=[queue_entry, next_listing, prepare, verify],
        )
    )

    payload = json.loads(store.for_agent())

    assert payload["entry_node_id"] == prepare.id
    assert {node["id"] for node in payload["nodes"]} == {prepare.id, verify.id}
    prepared_node = next(node for node in payload["nodes"] if node["id"] == prepare.id)
    assert prepared_node["target"] == "The authorized job's application form."
    assert prepared_node["action_details"].startswith("Use the visible Apply")
    assert prepared_node["success_criteria"] == "The matching application form is visible."
    verified_route = next(node for node in payload["nodes"] if node["id"] == verify.id)["routes"][0]
    assert verified_route["target_node_id"] == ""
    assert verified_route["handoff"] == "queue_controller"
