from slugs import slugify


def test_slugify_joins_words() -> None:
    assert slugify("Hello World") == "hello-world"
