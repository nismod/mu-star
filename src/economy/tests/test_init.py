from economy import main_roads


def test_default_main_roads_are_explicit():
    assert main_roads == ["trunk"]
