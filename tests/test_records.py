

def test_action_repr_matches_mind2web_format() -> None:
    from grounder.records import Element, action_repr

    assert action_repr(Element(id=1, role="link", text="Careers", tag="a")) == "[a]  Careers -> CLICK"
    assert action_repr(Element(id=2, role="searchbox", text="Find a location"), "Boston") == \
        "[searchbox]  Find a location -> TYPE: Boston"


def test_native_text_and_slider_controls_advertise_editing_operations() -> None:
    from grounder.records import Element
    from grounder_tool.server.control_ops import operation_example, semantic_operations

    text = Element(id=1, role="textbox", text="Label", tag="AXTextField")
    time_control = Element(id=2, role="textbox", text="", tag="AXDateTimeArea")
    slider = Element(id=3, role="slider", text="Volume", tag="AXSlider")
    assert "type" in semantic_operations(text)
    assert "type" in semantic_operations(time_control)
    assert "adjust" in semantic_operations(slider)
    assert operation_example("adjust", "ax3", slider) == {"op": "adjust", "ref": "ax3", "amount": 1}
