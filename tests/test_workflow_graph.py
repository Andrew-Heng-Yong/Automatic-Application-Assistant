import pytest

from backend.workflow_knowledge import NodeKind, WorkflowKnowledge, WorkflowNode


@pytest.fixture
def graph_view(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from workflow_graph import WorkflowGraphView

    app = QApplication.instance() or QApplication([])
    view = WorkflowGraphView()
    view.resize(800, 600)
    view.show()
    app.processEvents()
    yield view, app
    view.close()
    view.deleteLater()
    app.processEvents()


def test_graph_scene_includes_nodes_beyond_old_right_boundary(graph_view):
    view, app = graph_view
    far_node = WorkflowNode(
        id="far-right",
        name="Return to jobs",
        kind=NodeKind.CLICK_ITEM,
        instruction="Return to the jobs table.",
        target="The Done button.",
        action_details="Click Done once.",
        success_criteria="The jobs table is visible.",
        canvas_x=6370.0,
        canvas_y=55.0,
    )

    view.graph_scene.set_knowledge(
        WorkflowKnowledge(entry_node_id=far_node.id, nodes=[far_node])
    )
    app.processEvents()

    item_right = view.graph_scene.node_items[far_node.id].sceneBoundingRect().right()
    assert view.graph_scene.sceneRect().right() >= (
        item_right + view.graph_scene.HORIZONTAL_MARGIN
    )


def test_panning_near_right_edge_expands_canvas(graph_view):
    view, app = graph_view
    initial_right = view.graph_scene.sceneRect().right()

    view.centerOn(initial_right, 0.0)
    app.processEvents()
    view._expand_navigation_area()

    assert view.graph_scene.sceneRect().right() > initial_right
