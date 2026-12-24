"""Seeds a demo data folder for classes-prep-check.mjs and class-session-check.mjs: a NestJS course with one class in
each preparation state (pending, preparing, needs_approval, ready and failed_prep), a few commands in the logs and the
interface in English. The ready class («Upload files») is a whole class: its content (three sections with code and
sources from docs.nestjs.com, and the final activity) and the box.json of its preparation, from which the app rewrites
its environment (without it, the class's app and terminal routes answer 410). The demo's Docker is fake: nothing of
that environment ever starts.

Usage (from the repo root), with the demo already running on that folder (at start-up the app turns a class left in
`preparing` into `failed_prep`, so seeding first would lose that state):
    python scripts/demo_server.py --data-dir <data-dir>
    python scripts/browser-checks/seed_classes.py <data-dir>

It only uses the store's methods (never SQL by hand) and only writes inside <data-dir>. It refuses the app's data/
(the user's data), the demo's default data/demo/ and anything inside either, and a folder that already has a NestJS
course: seed a fresh, throwaway one.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.classes.box import ClassBox  # noqa: E402
from app.classes.content import Activity, ClassContent, Section, Source  # noqa: E402
from app.config import Settings  # noqa: E402
from app.store.courses import CommandEntry, NewClass, PendingPackage  # noqa: E402
from app.store.db import Store  # noqa: E402

TECHNOLOGY = "nestjs"
# The classes in route order, each with the state it is left in (the check finds them by these titles).
CLASSES = [
    ("Protect routes by role", "pending"),
    ("Validate incoming data", "preparing"),
    ("Queue emails with BullMQ", "needs_approval"),
    ("Upload files", "ready"),
    ("Cache responses with Redis", "failed_prep"),
]
STEP = "El instructor lee la documentación y escribe la clase"
FAILURE = "Los tests no pasaron con la solución."
PACKAGE = PendingPackage("nodemailer", "enviar los correos de la cola", "nodemailer.com")
STAMP = "2026-12-01T10:00:00+00:00"

# The ready class's content, as the preparer would leave it (it passes read_content). Section 1's code block has a line
# far wider than a phone: class-session-check.mjs checks that only the block scrolls sideways, never the page.
UPLOAD_DOCS = "https://docs.nestjs.com/techniques/file-upload"
PIPES_DOCS = "https://docs.nestjs.com/pipes"
LONG_LINE = ("    return { name: file.originalname, size: file.size, type: file.mimetype, receivedAt: new Date()"
             ".toISOString(), note: 'a long line on purpose: the code block scrolls sideways, never the page' };")
CONTENT = ClassContent(
    sections=(
        Section(
            title="Receive one file with FileInterceptor",
            spoken_intro="In this part you learn how a NestJS controller receives one uploaded file.",
            body=("A form that uploads a file sends it as `multipart/form-data`. NestJS reads it with **Multer**: put "
                  "`FileInterceptor` on the route and take the file with `@UploadedFile()`.\n\n"
                  "```ts\n"
                  "import { Controller, Post, UploadedFile, UseInterceptors } from '@nestjs/common';\n"
                  "import { FileInterceptor } from '@nestjs/platform-express';\n\n"
                  "@Controller('avatars')\n"
                  "export class AvatarsController {\n"
                  "  @Post()\n"
                  "  @UseInterceptors(FileInterceptor('file'))\n"
                  "  upload(@UploadedFile() file: Express.Multer.File) {\n"
                  f"{LONG_LINE}\n"
                  "  }\n"
                  "}\n"
                  "```\n\n"
                  "The text you pass to `FileInterceptor` is the name of the form field that carries the file."),
            narration=(
                "A form that uploads a file sends it as multipart form data, and NestJS reads it with a library "
                "called Multer.",
                "You put the file interceptor on the route, and you take the file with the uploaded file decorator.",
                "The text you give the interceptor is the name of the form field that carries the file.",
            ),
            sources=(Source("File upload", UPLOAD_DOCS),),
            try_it="Send a file to the route with `curl -F file=@photo.png http://localhost:3100/avatars`.",
        ),
        Section(
            title="Check the size and the type",
            spoken_intro="Now you make sure that the file is small enough and of the right type.",
            body=("A pipe checks the file before your method runs. `ParseFilePipe` takes a list of validators, and a "
                  "file that breaks one of them gets a `400 Bad Request`.\n\n"
                  "```ts\n"
                  "@UploadedFile(\n"
                  "  new ParseFilePipe({\n"
                  "    validators: [\n"
                  "      new MaxFileSizeValidator({ maxSize: 1_000_000 }),\n"
                  "      new FileTypeValidator({ fileType: /image\\/(png|jpeg)/ }),\n"
                  "    ],\n"
                  "  }),\n"
                  ")\n"
                  "file: Express.Multer.File,\n"
                  "```"),
            narration=(
                "A pipe checks the file before your method runs.",
                "The parse file pipe takes a list of validators: one for the largest size, in bytes, and one for "
                "the type of the file.",
                "A file that breaks a rule never reaches your code: the client gets a bad request error.",
            ),
            sources=(Source("File upload", UPLOAD_DOCS), Source("Pipes", PIPES_DOCS)),
            try_it=None,
        ),
        Section(
            title="Keep the files on disk",
            spoken_intro="Last, you decide where Multer keeps the files it receives.",
            body=("By default Multer keeps the file in memory, in `file.buffer`. Register `MulterModule` with a `dest` "
                  "and it writes each file to that folder instead:\n\n"
                  "```ts\n"
                  "MulterModule.register({ dest: './uploads' });\n"
                  "```\n\n"
                  "- In memory: fine for small files you process at once.\n"
                  "- On disk: better for files you keep."),
            narration=(
                "By default Multer keeps the file in memory.",
                "If you register the Multer module with a destination folder, it writes each file there instead.",
            ),
            sources=(Source("File upload", UPLOAD_DOCS),),
            try_it="Upload two files and look at the `uploads` folder.",
        ),
    ),
    activity=Activity(
        title="An avatar upload endpoint",
        brief=("Build `POST /avatars`. It receives one image in the `file` field, refuses a file over 1 MB or that "
               "is not a PNG or a JPEG, and answers with the file's name and size. Run the tests with "
               "`npx vitest run`."),
        requirements=(
            "POST /avatars takes one file from the form field file.",
            "A file over 1 MB is refused with 400.",
            "Only PNG and JPEG images are accepted.",
            "The answer has the file's original name and its size.",
        ),
        spoken_brief=("Build an endpoint that receives an avatar image, refuses a file that is too big or is not an "
                      "image, and answers with the file's name and size. Run the tests to check your work."),
    ),
    services=(),
)


def command(detail: str, exit_code: int | None, seconds: float, *, timed_out: bool = False,
            refused: bool = False) -> CommandEntry:
    return CommandEntry("app", "bash", detail, exit_code, seconds, timed_out, refused, "", STAMP)


def box(folder: Path, prep_dir: Path, prep_id: str) -> ClassBox:
    """The box.json a delivered class keeps in its preparation folder, as the preparation writes it. Its `docker_exe`
    is this Python (an absolute .exe that exists, as ClassBox.read demands, like the demo's fake Docker): nothing here
    ever runs it."""
    return ClassBox(folder=folder / "project", image="coach-class-nestjs:demo", network=f"coach-class-{prep_id}-net",
                    deps_volume=f"coach-class-{prep_id}-work", label=f"coach.prep={prep_id}", approved=(),
                    lock_mark=prep_dir / "lock.sha256", commands_log=prep_dir / "commands.jsonl",
                    docker_exe=str(Path(sys.executable).resolve()))


def refusal(data_dir: Path) -> str | None:
    """Why `data_dir` must not be seeded, or None: it is an app's data/ folder (the user's data), the demo's default
    data/demo/ or inside either. An app's data/ is this copy's, or any `data` folder next to an `app/main.py` (another
    copy of the app, such as the main checkout seen from a worktree)."""
    path = data_dir.resolve()
    for folder in (path, *path.parents):
        if folder.name == "data" and (folder.parent == ROOT or (folder.parent / "app" / "main.py").is_file()):
            demo = folder / "demo"
            if path == demo or demo in path.parents:
                return f"{path} is the demo's default data/demo/ or inside it: seed only a throwaway --data-dir."
            return f"{path} is the app's own data/ or inside it: seed only a throwaway --data-dir."
    return None


def seed(data_dir: Path) -> dict[str, int]:
    """Creates the course and leaves each class in its state; returns the class ids by title. Nothing is touched in a
    folder it refuses (see refusal)."""
    if reason := refusal(data_dir):
        raise SystemExit(reason)
    settings = Settings(data_dir=data_dir)
    store = Store(settings.db_path, settings.audio_dir)
    if store.course_for(TECHNOLOGY) is not None:
        raise SystemExit(f"{data_dir} already has a {TECHNOLOGY} course: seed a fresh --data-dir.")
    store.save_profile(replace(store.get_profile(), language="en"))
    course = store.create_course(TECHNOLOGY, "Modules, controllers and providers.", False)
    docs = ("https://docs.nestjs.com/guards",)
    store.replace_route(course.id, [NewClass(title, "Why this class, in one line.", "new", docs if index == 0 else (),
                                             ()) for index, (title, _) in enumerate(CLASSES)])
    ids = {c.title: c.id for c in store.get_course(course.id).classes}
    for title, status in CLASSES:
        if status == "pending":
            continue
        class_id = ids[title]
        prep_id = f"seed-{class_id}"
        prep_dir = data_dir / "classes" / "prep" / prep_id
        prep_dir.mkdir(parents=True, exist_ok=True)
        store.begin_preparation(class_id, prep_id, str(prep_dir), STEP)
        if status == "preparing":
            store.add_class_commands(class_id, prep_id, [command("npm ci", 0, 41.6), command("npm run build", 2, 7.2)])
        elif status == "needs_approval":
            store.ask_package(class_id, prep_id, PACKAGE)
        elif status == "ready":
            folder = data_dir / "clases" / "nestjs-upload-files"
            (folder / "project").mkdir(parents=True, exist_ok=True)
            # The class terminal's launcher: the demo never opens it (it only logs what it would open). The app
            # rewrites it, and the compose, from box.json before using them.
            (prep_dir / "terminal.cmd").write_text("@echo off\r\necho Demo class terminal.\r\n", encoding="utf-8")
            box(folder, prep_dir, prep_id).write(prep_dir / "box.json")
            store.add_class_commands(class_id, prep_id, [
                command("npm ci", 0, 38.2), command("npm test", 0, 12.4),
                command("npm run e2e -- --watch", None, 300, timed_out=True),
                command("curl https://example.com", None, 0, refused=True),
            ])
            store.finish_preparation(class_id, prep_id, folder=str(folder), deps_volume=f"coach-class-{prep_id}-deps",
                                     test_count=4, content_json=CONTENT.to_json())
        elif status == "failed_prep":
            store.add_class_commands(class_id, prep_id, [command("npm test", 1, 9.8)])
            store.fail_preparation(class_id, prep_id, FAILURE)
    return ids


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Seed a demo data folder for classes-prep-check.mjs and class-session-check.mjs.")
    parser.add_argument("data_dir", type=Path, help="the demo's --data-dir (never the user's data/)")
    args = parser.parse_args(argv)
    print(json.dumps(seed(args.data_dir.resolve()), ensure_ascii=False))


if __name__ == "__main__":
    main()
