"""Memory and skills progressive disclosure."""

from delegata.memory import append_memory, list_memory, read_memory
from delegata.skills import list_skills, load_skill


def test_memory_read_append_list(tmp_paths):
    (tmp_paths / "memory" / "identity.md").write_text(
        "# Identity\n\nHello.\n", encoding="utf-8"
    )
    assert "Hello" in read_memory("identity")
    append_memory("decisions", "- chose gemini")
    assert "chose gemini" in read_memory("decisions")
    names = {item["name"] for item in list_memory()}
    assert names == {"identity", "preferences", "people", "decisions"}


def test_skills_load(tmp_paths):
    (tmp_paths / "skills" / "demo.md").write_text(
        "---\ndescription: Demo skill\n---\n\n# Demo\n\nDo the thing.\n",
        encoding="utf-8",
    )
    listed = list_skills()
    assert listed[0]["name"] == "demo"
    assert listed[0]["description"] == "Demo skill"
    skill = load_skill("demo")
    assert "Do the thing" in skill.body
