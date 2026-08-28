from screen_mirror.medium import medium_uid_is_logged_in, medium_url_is_auth_flow
from screen_mirror.session import VIEW_H, VIEW_W, map_click


def test_map_click_clamps():
    assert map_click(0, 0) == (0, 0)
    assert map_click(1, 1) == (VIEW_W - 1, VIEW_H - 1)
    assert map_click(0.5, 0.5) == (640, 400)


def test_medium_uid():
    assert medium_uid_is_logged_in("abc123")
    assert not medium_uid_is_logged_in("lo_deadbeef")
    assert not medium_uid_is_logged_in("")


def test_medium_auth_flow_urls():
    assert medium_url_is_auth_flow("https://medium.com/m/signin")
    assert medium_url_is_auth_flow("https://medium.com/m/callback/email?token=x")
    assert not medium_url_is_auth_flow("https://medium.com/")
