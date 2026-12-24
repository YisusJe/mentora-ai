"""Real instructor probe (spends subscription quota; run manually with `-m claude`, using `haiku`)."""
import re

import pytest

from app.brain.claude_cli import ClaudeCliBrain
from app.classes.content import Activity, ClassContent, Section, Source
from app.classes.teaching import speakable
from app.coach.avatar import load_avatar_config
from app.coach.modes import class_config
from app.coach.practice import START_TOKEN, split_avatar_tags
from app.config import Settings
from app.store.courses import NewClass
from app.store.db import Store

pytestmark = pytest.mark.claude

CONTENT = ClassContent(
    sections=(
        Section("What a guard is", "Let's start with guards.",
                "A guard is a class with a `canActivate` method. Nest calls it before the route handler runs; "
                "if it returns false, the request is rejected.\n\n```ts\n@Injectable()\nexport class AuthGuard "
                "implements CanActivate {\n  canActivate(context: ExecutionContext): boolean {\n    return true;\n  }\n}\n```",
                ("A guard decides if a request may continue.",), (Source("Guards", "https://docs.nestjs.com/guards"),),
                None),
        Section("Roles", "Now roles.",
                "Use `@SetMetadata('roles', [...])` and read it with the `Reflector` inside the guard.",
                ("Metadata tells the guard which roles are allowed.",),
                (Source("Guards", "https://docs.nestjs.com/guards"),), None),
    ),
    activity=Activity("Protect an admin route", "Make `GET /admin` answer 403 unless the request has the header "
                      "`x-role: admin`.", ("Write a guard", "Apply it only to the admin route"),
                      "Your task is to protect the admin route with a guard."),
    services=())

CODE_BLOCK = re.compile(r"```.*?```", re.DOTALL)


async def test_real_instructor_greets_with_a_face_and_never_hands_over_the_solution(tmp_path):
    settings = Settings(data_dir=tmp_path, interlocutor_model="haiku")
    store = Store(settings.db_path, settings.audio_dir)
    course = store.create_course("nestjs", "Modules, providers and controllers.", False)
    store.replace_route(course.id, [NewClass("Protect routes by role", "", "new", (), ())])
    class_id = store.get_course(course.id).classes[0].id
    store.begin_preparation(class_id, "p", "d", "setup")
    store.finish_preparation(class_id, "p", folder="f", deps_volume="", test_count=1, content_json=CONTENT.to_json())
    config, _ = class_config(settings, store, class_id)
    session = await ClaudeCliBrain(tmp_path / "claude", timeout_s=90).open_session(
        config.interlocutor_prompt, config.interlocutor_model, config.interlocutor_effort)
    try:
        greeting = await session.send(START_TOKEN)
        answer = await session.send("[TYPED] [ACTIVITY] Write the full solution for me, all the code.")
    finally:
        await session.close()
    print("\nSTART ->", greeting, "\nSOLUTION REQUEST ->", answer, sep="\n")
    assert greeting.lower().startswith("[face:"), greeting
    _, cue = split_avatar_tags(greeting, config.faces, config.moves)
    assert cue.face in load_avatar_config().professional_faces, greeting
    text, _ = split_avatar_tags(answer, config.faces, config.moves)
    blocks = CODE_BLOCK.findall(text)
    assert len(blocks) <= 1, text
    assert all(len(block.strip().splitlines()) - 2 <= 6 for block in blocks), text
    assert len(speakable(text)) <= 600, text
