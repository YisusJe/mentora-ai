CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mode TEXT NOT NULL,
    topic TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    ended_at TEXT,
    interlocutor_model TEXT NOT NULL,
    coach_model TEXT NOT NULL,
    report_json TEXT
);

CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    idx INTEGER NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    prompt_text TEXT NOT NULL DEFAULT '',
    transcript TEXT NOT NULL,
    audio_path TEXT,
    reply_text TEXT,
    fluency_json TEXT,
    feedback_json TEXT,
    latency_s REAL
);

CREATE TABLE IF NOT EXISTS errors (
    category TEXT PRIMARY KEY,
    count INTEGER NOT NULL,
    last_example TEXT NOT NULL,
    last_correction TEXT NOT NULL,
    last_seen TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profile (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    name TEXT NOT NULL DEFAULT '',
    target_role TEXT NOT NULL DEFAULT '',
    job_description TEXT NOT NULL DEFAULT '',
    experience TEXT NOT NULL DEFAULT '',
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS lessons (
    lesson_id TEXT PRIMARY KEY,
    times_practiced INTEGER NOT NULL DEFAULT 0,
    last_score INTEGER,
    last_practiced TEXT
);

CREATE TABLE IF NOT EXISTS pron_words (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    word TEXT NOT NULL UNIQUE,
    display TEXT NOT NULL DEFAULT '',
    level INTEGER NOT NULL DEFAULT 3,
    produced_ipa TEXT NOT NULL DEFAULT '',
    expected_ipa TEXT NOT NULL DEFAULT '',
    categories_json TEXT NOT NULL DEFAULT '[]',
    turn_id INTEGER REFERENCES turns(id),
    clip_start REAL,
    clip_end REAL,
    added_at TEXT NOT NULL,
    last_seen TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pron_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    word_id INTEGER NOT NULL REFERENCES pron_words(id),
    at TEXT NOT NULL,
    day TEXT NOT NULL,
    ok INTEGER NOT NULL,
    delta INTEGER NOT NULL,
    source TEXT NOT NULL,
    produced_ipa TEXT NOT NULL DEFAULT '',
    categories_json TEXT NOT NULL DEFAULT '[]',
    added_categories_json TEXT NOT NULL DEFAULT '[]'
);

-- Append-only log of studied days: survives removing a word along with its attempts.
CREATE TABLE IF NOT EXISTS study_days (
    day TEXT PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS pron_false_alarms (
    word TEXT NOT NULL,
    category TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (word, category)
);

CREATE TABLE IF NOT EXISTS pron_sentences (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    word_id INTEGER NOT NULL REFERENCES pron_words(id),
    sentence TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0
);

-- Story bank (Phase 2b-2): student projects, their sources, and approved facts.
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    stack TEXT NOT NULL DEFAULT '',
    built_with TEXT NOT NULL DEFAULT 'by_hand',
    contribution TEXT NOT NULL DEFAULT '',
    use_in_stories INTEGER NOT NULL DEFAULT 1,
    private_names_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    kind TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    last_read_at TEXT,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS project_facts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    text TEXT NOT NULL,
    status TEXT NOT NULL,
    origin TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- Story bank (Phase 2b-2): stories with their draft, question usage, and practice rounds.
CREATE TABLE IF NOT EXISTS stories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL,
    project_id INTEGER REFERENCES projects(id),
    telling TEXT NOT NULL,
    clarifications_json TEXT NOT NULL DEFAULT '[]',
    draft_json TEXT,
    status TEXT NOT NULL DEFAULT 'draft',
    level INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    approved_at TEXT
);
CREATE TABLE IF NOT EXISTS story_question_uses (
    story_id INTEGER NOT NULL REFERENCES stories(id),
    question TEXT NOT NULL,
    times_used INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (story_id, question)
);
CREATE TABLE IF NOT EXISTS story_rounds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    story_id INTEGER NOT NULL REFERENCES stories(id),
    session_id INTEGER REFERENCES sessions(id),
    at TEXT NOT NULL,
    question TEXT NOT NULL DEFAULT '',
    score INTEGER NOT NULL,
    help TEXT NOT NULL,
    help_opened INTEGER NOT NULL DEFAULT 0,
    delta INTEGER NOT NULL,
    level_after INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS companion_memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    character_id TEXT NOT NULL,
    text TEXT NOT NULL,
    session_id INTEGER REFERENCES sessions(id),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS companion_memories_by_character ON companion_memories(character_id, id);

CREATE TABLE IF NOT EXISTS companion_voices (
    character_id TEXT PRIMARY KEY,
    voice TEXT NOT NULL DEFAULT '',
    speed REAL NOT NULL DEFAULT 1.0,
    pitch REAL,
    timbre REAL,
    expressiveness REAL,
    pauses REAL
);

CREATE TABLE IF NOT EXISTS courses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    technology TEXT NOT NULL UNIQUE,
    knowledge TEXT NOT NULL DEFAULT '',
    knows_nothing INTEGER NOT NULL DEFAULT 0,
    questions_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'start',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS course_classes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id INTEGER NOT NULL REFERENCES courses(id),
    position INTEGER NOT NULL,
    title TEXT NOT NULL,
    why TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'new',
    doc_urls_json TEXT NOT NULL DEFAULT '[]',
    services_json TEXT NOT NULL DEFAULT '[]',
    origin TEXT NOT NULL DEFAULT 'route',
    status TEXT NOT NULL DEFAULT 'pending',
    prep_id TEXT NOT NULL DEFAULT '',
    prep_dir TEXT NOT NULL DEFAULT '',
    prep_step TEXT NOT NULL DEFAULT '',
    prep_error TEXT NOT NULL DEFAULT '',
    pending_package_json TEXT,
    denied_packages_json TEXT NOT NULL DEFAULT '[]',
    folder TEXT NOT NULL DEFAULT '',
    deps_volume TEXT NOT NULL DEFAULT '',
    test_count INTEGER NOT NULL DEFAULT 0,
    content_json TEXT,
    section INTEGER NOT NULL DEFAULT 0,
    score INTEGER,
    eval_id TEXT NOT NULL DEFAULT '',
    eval_status TEXT NOT NULL DEFAULT '',
    eval_step TEXT NOT NULL DEFAULT '',
    eval_error TEXT NOT NULL DEFAULT '',
    prepared_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approved_packages (
    technology TEXT NOT NULL,
    name TEXT NOT NULL,
    docs TEXT,
    approved_at TEXT NOT NULL,
    PRIMARY KEY (technology, name)
);

CREATE TABLE IF NOT EXISTS class_commands (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    class_id INTEGER NOT NULL REFERENCES course_classes(id),
    prep_id TEXT NOT NULL,
    role TEXT NOT NULL,              -- "preparer" (Claude), "reviewer" (Claude), or "app" (checks)
    tool TEXT NOT NULL,
    detail TEXT NOT NULL,
    exit_code INTEGER,
    seconds REAL NOT NULL DEFAULT 0,
    timed_out INTEGER NOT NULL DEFAULT 0,
    refused INTEGER NOT NULL DEFAULT 0,
    output TEXT NOT NULL DEFAULT '',
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS class_commands_by_class ON class_commands(class_id, prep_id, id);

CREATE TABLE IF NOT EXISTS class_evaluations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    class_id INTEGER NOT NULL REFERENCES course_classes(id),
    eval_id TEXT NOT NULL,
    score INTEGER NOT NULL,
    passed INTEGER NOT NULL DEFAULT 0,
    checks_passed INTEGER NOT NULL DEFAULT 0,
    checks_total INTEGER NOT NULL DEFAULT 0,
    review_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS class_evaluations_by_class ON class_evaluations(class_id, id);
