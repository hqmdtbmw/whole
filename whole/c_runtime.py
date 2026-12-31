"""Whole Systems rc3: a runnable C runtime library + Rust skeleton.

rc1 ejected capability-checked *stubs* that returned
``WHOLE_ERR_NOT_IMPLEMENTED``. rc2 ejected a small runtime that
actually runs, in plain C11 with no allocation and no dependencies;
rc3 adds queue/store persistence across process restarts:

- a **capability table** (register components, look up their declared
  mask, check a required mask — denial is a status, not a crash),
- a **priority scheduler queue** (higher priority first, FIFO within a
  priority, cancel by id, fixed capacity),
- a **filesystem-shaped in-memory store** (absolute paths, ``..``
  refused, put/get/delete/exists, fixed capacity and value size), and
- **state persistence** (``whole_rt_save``/``whole_rt_load``): the
  whole runtime — components, scheduler queue including its FIFO
  sequence counter, and store — serialises to a bounded, checksummed
  text state file (written via a temp file + rename) and restores in
  a later process. Corrupt, truncated, oversized or wrong-version
  state is refused cleanly (``WHOLE_RT_ERR_CORRUPT``) and the live
  runtime is left untouched: load parses into a scratch runtime and
  only commits on full success. Persistence is hosted file I/O
  (``stdio``); the Rust skeleton has no filesystem and no equivalent.

When a graph is supplied, its systems components are baked into the
table ``whole_rt_init`` starts from. This is a user-space runtime
slice: it schedules entries in an array, not processes on a CPU, and
the store is memory, not a disk filesystem. See docs/SYSTEMS.md.

The Rust half (:func:`emit_rust_runtime`) is the same shape as a
``no_std`` skeleton. **rustc is absent from the build environment**,
so it is only structurally checked (:func:`validate_rust_skeleton`:
balanced delimiters outside strings/comments, required items, no
``std::`` paths). It has never been compiled here; do not claim
otherwise. Where rustc exists, compile it before trusting it.
"""
import os
import re

from . import systems as _systems

MAX_COMPONENTS = 64
MAX_TASKS = 64
MAX_STORE_ENTRIES = 64
MAX_VALUE_BYTES = 256


def _cap_defs(prefix):
    return [(cap, 1 << i) for i, cap in enumerate(_systems.CAPABILITIES)]


def _graph_table(graph):
    """[(name, role, mask, bounds_text)] from a graph, or []."""
    if graph is None:
        return []
    rows = []
    for comp in _systems.components(graph):
        if comp["role"] is None:
            continue
        mask = 0
        for cap in comp["capabilities"]:
            if cap in _systems.CAPABILITIES:
                mask |= 1 << _systems.CAPABILITIES.index(cap)
        bounds = "; ".join(
            f"{cap}:{value}" for cap in sorted(comp["bounds"])
            for value in comp["bounds"][cap])
        rows.append((comp["name"], comp["role"], mask, bounds))
    return rows


def _c_string(text):
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') \
        .replace("\n", " ") + '"'


# ---------------------------------------------------------------------------
# C runtime
# ---------------------------------------------------------------------------

def emit_c_runtime_header(graph=None):
    product = _systems._product_name(graph) if graph else "Whole"
    lines = [
        f"/* {product} systems runtime, ejected by Whole (rc2).",
        " * Capability table + priority scheduler queue + in-memory",
        " * filesystem-shaped store. Plain C11, no allocation, fixed",
        " * capacities. User-space slice: not a kernel, not a disk. */",
        "#ifndef WHOLE_RUNTIME_H",
        "#define WHOLE_RUNTIME_H",
        "",
        "#include <stdbool.h>",
        "#include <stddef.h>",
        "#include <stdint.h>",
        "",
        "#ifdef __cplusplus",
        'extern "C" {',
        "#endif",
        "",
        f"#define WHOLE_RT_MAX_COMPONENTS {MAX_COMPONENTS}",
        f"#define WHOLE_RT_MAX_TASKS {MAX_TASKS}",
        f"#define WHOLE_RT_MAX_STORE_ENTRIES {MAX_STORE_ENTRIES}",
        f"#define WHOLE_RT_MAX_VALUE_BYTES {MAX_VALUE_BYTES}",
        "#define WHOLE_RT_NAME_MAX 32",
        "#define WHOLE_RT_PATH_MAX 128",
        "/* Persistence bounds: state files larger than this are",
        " * refused as corrupt before parsing. The worst-case valid",
        " * state (full tables, hex-encoded) is well under it. */",
        "#define WHOLE_RT_STATE_VERSION 1",
        "#define WHOLE_RT_STATE_MAX_BYTES 262144",
        "#define WHOLE_RT_STATE_PATH_MAX 512",
        "",
        "typedef enum {",
        "    WHOLE_RT_OK = 0,",
        "    WHOLE_RT_ERR_CAPABILITY = 1, /* required mask not held */",
        "    WHOLE_RT_ERR_INVALID = 2,",
        "    WHOLE_RT_ERR_NOT_FOUND = 3,",
        "    WHOLE_RT_ERR_FULL = 4,",
        "    WHOLE_RT_ERR_EMPTY = 5,",
        "    WHOLE_RT_ERR_DUPLICATE = 6,",
        "    WHOLE_RT_ERR_CORRUPT = 7, /* state file failed validation */",
        "    WHOLE_RT_ERR_IO = 8       /* state file could not be read/written */",
        "} whole_rt_status_t;",
        "",
        "/* Capability bits: same order as whole.systems.CAPABILITIES. */",
        "typedef uint32_t whole_rt_caps_t;",
    ]
    for cap, bit in _cap_defs("WHOLE_RT_CAP_"):
        lines.append(f"#define WHOLE_RT_CAP_{cap.upper()} "
                     f"((whole_rt_caps_t){bit}u)")
    lines += [
        "",
        "typedef struct {",
        "    char name[WHOLE_RT_NAME_MAX];",
        "    char role[WHOLE_RT_NAME_MAX];",
        "    whole_rt_caps_t caps;",
        "} whole_rt_component_t;",
        "",
        "typedef struct {",
        "    uint32_t id;",
        "    char name[WHOLE_RT_NAME_MAX];",
        "    int32_t priority;  /* higher runs first */",
        "    uint64_t sequence; /* FIFO tie-break, assigned on enqueue */",
        "} whole_rt_task_t;",
        "",
        "typedef struct {",
        "    char path[WHOLE_RT_PATH_MAX];",
        "    unsigned char data[WHOLE_RT_MAX_VALUE_BYTES];",
        "    size_t length;",
        "    bool used;",
        "} whole_rt_store_entry_t;",
        "",
        "typedef struct {",
        "    whole_rt_component_t components[WHOLE_RT_MAX_COMPONENTS];",
        "    size_t component_count;",
        "    whole_rt_task_t tasks[WHOLE_RT_MAX_TASKS];",
        "    size_t task_count;",
        "    uint64_t next_sequence;",
        "    whole_rt_store_entry_t store[WHOLE_RT_MAX_STORE_ENTRIES];",
        "    size_t store_count;",
        "} whole_rt_t;",
        "",
        "/* Zero the runtime and load the graph's declared components. */",
        "void whole_rt_init(whole_rt_t *rt);",
        "",
        "/* Capability table. */",
        "whole_rt_status_t whole_rt_register_component(",
        "    whole_rt_t *rt, const char *name, const char *role,",
        "    whole_rt_caps_t caps);",
        "whole_rt_status_t whole_rt_component_caps(",
        "    const whole_rt_t *rt, const char *name, whole_rt_caps_t *out);",
        "/* OK when `name` holds every bit in `required`, else",
        " * WHOLE_RT_ERR_CAPABILITY (or NOT_FOUND for unknown names). */",
        "whole_rt_status_t whole_rt_check_capability(",
        "    const whole_rt_t *rt, const char *name,",
        "    whole_rt_caps_t required);",
        "size_t whole_rt_component_count(const whole_rt_t *rt);",
        "",
        "/* Priority scheduler queue: higher priority first, FIFO ties. */",
        "whole_rt_status_t whole_rt_scheduler_enqueue(",
        "    whole_rt_t *rt, uint32_t id, const char *name,",
        "    int32_t priority);",
        "whole_rt_status_t whole_rt_scheduler_peek(",
        "    const whole_rt_t *rt, whole_rt_task_t *out);",
        "whole_rt_status_t whole_rt_scheduler_next(",
        "    whole_rt_t *rt, whole_rt_task_t *out);",
        "whole_rt_status_t whole_rt_scheduler_cancel(",
        "    whole_rt_t *rt, uint32_t id);",
        "size_t whole_rt_scheduler_count(const whole_rt_t *rt);",
        "",
        "/* Filesystem-shaped in-memory store. Paths are absolute,",
        " * '/'-separated, and may not contain '.' or '..' segments. */",
        "whole_rt_status_t whole_rt_store_put(",
        "    whole_rt_t *rt, const char *path, const void *data,",
        "    size_t length);",
        "whole_rt_status_t whole_rt_store_get(",
        "    const whole_rt_t *rt, const char *path, void *buffer,",
        "    size_t buffer_capacity, size_t *out_length);",
        "whole_rt_status_t whole_rt_store_delete(",
        "    whole_rt_t *rt, const char *path);",
        "bool whole_rt_store_exists(const whole_rt_t *rt, const char *path);",
        "size_t whole_rt_store_count(const whole_rt_t *rt);",
        "",
        "/* Persistence: serialise the whole runtime (components,",
        " * scheduler queue + sequence counter, store) to a bounded,",
        " * checksummed state file and restore it in a later process.",
        " * Save writes '<path>.tmp' then renames over '<path>'. Load",
        " * validates magic/version, counts, duplicates, path rules,",
        " * lengths and the checksum into a scratch runtime first:",
        " * on WHOLE_RT_ERR_CORRUPT the live runtime is unchanged.",
        " * Missing file is WHOLE_RT_ERR_NOT_FOUND. Hosted file I/O",
        " * (stdio); there is no persistence without a filesystem. */",
        "whole_rt_status_t whole_rt_save(const whole_rt_t *rt,",
        "                                const char *path);",
        "whole_rt_status_t whole_rt_load(whole_rt_t *rt,",
        "                                const char *path);",
        "",
        "#ifdef __cplusplus",
        "}",
        "#endif",
        "",
        "#endif /* WHOLE_RUNTIME_H */",
        "",
    ]
    return "\n".join(lines)



# Persistence implementation appended to the ejected C source (rc3).
# Format (text, hex-encoded strings/values, FNV-1a checksum):
#   WHOLE_RT_STATE 1
#   components <n>            C <hexname> <hexrole> <caps>
#   tasks <n> <next_sequence> T <id> <priority> <sequence> <hexname>
#   store <n>                 S <hexpath> <length> <hexdata|->
#   checksum <8 hex digits>   (over every byte before this line)
#   END
_PERSISTENCE_C = r"""
/* ---- persistence (rc3): bounded, checksummed state file ---- */
#include <errno.h>
#include <stdio.h>

static uint32_t state_fnv1a(const unsigned char *data, size_t length) {
    uint32_t hash = 2166136261u;
    size_t i;
    for (i = 0; i < length; i++) {
        hash ^= (uint32_t)data[i];
        hash *= 16777619u;
    }
    return hash;
}

static void hex_encode(char *dst, const unsigned char *src,
                       size_t length) {
    static const char digits[] = "0123456789abcdef";
    size_t i;
    for (i = 0; i < length; i++) {
        dst[2 * i] = digits[src[i] >> 4];
        dst[2 * i + 1] = digits[src[i] & 0x0F];
    }
    dst[2 * length] = '\0';
}

static bool emit_line(FILE *file, const char *line, uint32_t *hash) {
    size_t length = strlen(line);
    size_t i;
    if (fwrite(line, 1, length, file) != length) { return false; }
    for (i = 0; i < length; i++) {
        *hash ^= (uint32_t)(unsigned char)line[i];
        *hash *= 16777619u;
    }
    return true;
}

whole_rt_status_t whole_rt_save(const whole_rt_t *rt,
                                const char *path) {
    char tmp_path[WHOLE_RT_STATE_PATH_MAX];
    char line[1024];
    char hex_a[2 * WHOLE_RT_PATH_MAX + 1];
    char hex_b[2 * WHOLE_RT_MAX_VALUE_BYTES + 1];
    FILE *file;
    uint32_t hash = 2166136261u;
    size_t i;
    size_t used = 0;
    bool ok = true;

    if (rt == NULL || path == NULL || path[0] == '\0' ||
        strlen(path) + 5 >= sizeof(tmp_path) ||
        rt->component_count > WHOLE_RT_MAX_COMPONENTS ||
        rt->task_count > WHOLE_RT_MAX_TASKS) {
        return WHOLE_RT_ERR_INVALID;
    }
    for (i = 0; i < WHOLE_RT_MAX_STORE_ENTRIES; i++) {
        if (rt->store[i].used) { used++; }
    }
    if (used != rt->store_count) { return WHOLE_RT_ERR_INVALID; }
    snprintf(tmp_path, sizeof(tmp_path), "%s.tmp", path);
    file = fopen(tmp_path, "wb");
    if (file == NULL) { return WHOLE_RT_ERR_IO; }

    snprintf(line, sizeof(line), "WHOLE_RT_STATE %d\n",
             WHOLE_RT_STATE_VERSION);
    ok = emit_line(file, line, &hash);
    snprintf(line, sizeof(line), "components %zu\n",
             rt->component_count);
    ok = ok && emit_line(file, line, &hash);
    for (i = 0; ok && i < rt->component_count; i++) {
        const whole_rt_component_t *c = &rt->components[i];
        hex_encode(hex_a, (const unsigned char *)c->name,
                   strlen(c->name));
        hex_encode(hex_b, (const unsigned char *)c->role,
                   strlen(c->role));
        snprintf(line, sizeof(line), "C %s %s %lu\n", hex_a, hex_b,
                 (unsigned long)c->caps);
        ok = emit_line(file, line, &hash);
    }
    snprintf(line, sizeof(line), "tasks %zu %llu\n", rt->task_count,
             (unsigned long long)rt->next_sequence);
    ok = ok && emit_line(file, line, &hash);
    for (i = 0; ok && i < rt->task_count; i++) {
        const whole_rt_task_t *t = &rt->tasks[i];
        hex_encode(hex_a, (const unsigned char *)t->name,
                   strlen(t->name));
        snprintf(line, sizeof(line), "T %lu %ld %llu %s\n",
                 (unsigned long)t->id, (long)t->priority,
                 (unsigned long long)t->sequence, hex_a);
        ok = emit_line(file, line, &hash);
    }
    snprintf(line, sizeof(line), "store %zu\n", used);
    ok = ok && emit_line(file, line, &hash);
    for (i = 0; ok && i < WHOLE_RT_MAX_STORE_ENTRIES; i++) {
        const whole_rt_store_entry_t *e = &rt->store[i];
        if (!e->used) { continue; }
        hex_encode(hex_a, (const unsigned char *)e->path,
                   strlen(e->path));
        if (e->length > 0) {
            hex_encode(hex_b, e->data, e->length);
        } else {
            snprintf(hex_b, sizeof(hex_b), "-");
        }
        snprintf(line, sizeof(line), "S %s %zu %s\n", hex_a,
                 e->length, hex_b);
        ok = emit_line(file, line, &hash);
    }
    if (ok) {
        /* The checksum line itself is not checksummed. */
        snprintf(line, sizeof(line), "checksum %08lx\nEND\n",
                 (unsigned long)hash);
        ok = fwrite(line, 1, strlen(line), file) == strlen(line);
    }
    if (fclose(file) != 0) { ok = false; }
    if (!ok || rename(tmp_path, path) != 0) {
        remove(tmp_path);
        return WHOLE_RT_ERR_IO;
    }
    return WHOLE_RT_OK;
}

/* Strict tokeniser: single-space separated, no empty tokens. */
static int split_line(char *line, char **tokens, int max_tokens) {
    int count = 0;
    char *cursor = line;
    if (line[0] == '\0' || line[0] == ' ') { return -1; }
    while (true) {
        char *space;
        if (count >= max_tokens) { return -1; }
        tokens[count++] = cursor;
        space = strchr(cursor, ' ');
        if (space == NULL) { break; }
        *space = '\0';
        cursor = space + 1;
        if (cursor[0] == '\0' || cursor[0] == ' ') { return -1; }
    }
    return count;
}

static bool parse_u64(const char *text, uint64_t *out) {
    uint64_t value = 0;
    size_t i;
    if (text[0] == '\0') { return false; }
    for (i = 0; text[i] != '\0'; i++) {
        unsigned digit;
        if (text[i] < '0' || text[i] > '9') { return false; }
        digit = (unsigned)(text[i] - '0');
        if (value > (UINT64_MAX - digit) / 10u) { return false; }
        value = value * 10u + digit;
    }
    *out = value;
    return true;
}

static bool parse_i32(const char *text, int32_t *out) {
    uint64_t magnitude;
    bool negative = false;
    if (text[0] == '-') {
        negative = true;
        text++;
    }
    if (!parse_u64(text, &magnitude)) { return false; }
    if (negative) {
        if (magnitude > 2147483648ull) { return false; }
        *out = magnitude == 2147483648ull ? INT32_MIN
                                          : -(int32_t)magnitude;
    } else {
        if (magnitude > 2147483647ull) { return false; }
        *out = (int32_t)magnitude;
    }
    return true;
}

static int hex_digit(char c) {
    if (c >= '0' && c <= '9') { return c - '0'; }
    if (c >= 'a' && c <= 'f') { return c - 'a' + 10; }
    if (c >= 'A' && c <= 'F') { return c - 'A' + 10; }
    return -1;
}

/* Decode hex into dst (capacity bytes, NUL-terminated). Returns the
 * decoded length, or -1 when malformed / over capacity. */
static long hex_decode(const char *text, unsigned char *dst,
                       size_t capacity) {
    size_t length = strlen(text);
    size_t i;
    if (length == 0 || length % 2 != 0 || length / 2 >= capacity) {
        return -1;
    }
    for (i = 0; i < length / 2; i++) {
        int hi = hex_digit(text[2 * i]);
        int lo = hex_digit(text[2 * i + 1]);
        if (hi < 0 || lo < 0) { return -1; }
        dst[i] = (unsigned char)((hi << 4) | lo);
    }
    dst[length / 2] = '\0';
    return (long)(length / 2);
}

typedef struct {
    char *cursor;
    char *end;
} line_reader_t;

/* Next newline-terminated line (newline stripped), or NULL. A final
 * line without its newline is truncation: refused. */
static char *next_line(line_reader_t *reader, char **line_start) {
    char *newline;
    if (reader->cursor >= reader->end) { return NULL; }
    *line_start = reader->cursor;
    newline = memchr(reader->cursor, '\n',
                     (size_t)(reader->end - reader->cursor));
    if (newline == NULL) { return NULL; }
    *newline = '\0';
    reader->cursor = newline + 1;
    return *line_start;
}

whole_rt_status_t whole_rt_load(whole_rt_t *rt, const char *path) {
    /* Static scratch: load is not reentrant/thread-safe, like the
     * rest of this runtime. The live runtime is only overwritten
     * after the whole file validates. */
    static char buffer[WHOLE_RT_STATE_MAX_BYTES + 1];
    static whole_rt_t scratch;
    FILE *file;
    size_t length;
    line_reader_t reader;
    char *line;
    char *line_start;
    char *tokens[6];
    uint64_t count;
    uint64_t i;
    size_t checksum_offset = 0;
    uint32_t expected_hash = 0;

    if (rt == NULL || path == NULL || path[0] == '\0' ||
        strlen(path) >= WHOLE_RT_STATE_PATH_MAX) {
        return WHOLE_RT_ERR_INVALID;
    }
    file = fopen(path, "rb");
    if (file == NULL) {
        return errno == ENOENT ? WHOLE_RT_ERR_NOT_FOUND
                               : WHOLE_RT_ERR_IO;
    }
    length = fread(buffer, 1, sizeof(buffer), file);
    if (ferror(file)) {
        fclose(file);
        return WHOLE_RT_ERR_IO;
    }
    fclose(file);
    if (length > WHOLE_RT_STATE_MAX_BYTES ||
        memchr(buffer, '\0', length) != NULL) {
        return WHOLE_RT_ERR_CORRUPT; /* oversized or binary garbage */
    }
    buffer[length] = '\0';
    /* Hash the payload before the parser mutates the buffer. The
     * checksum line is located now and its position re-checked
     * when the parser reaches it. */
    {
        size_t i;
        size_t found = (size_t)-1;
        for (i = 0; i + 10 < length; i++) {
            if (memcmp(buffer + i, "\nchecksum ", 10) == 0) {
                found = i + 1;
            }
        }
        if (found == (size_t)-1) { return WHOLE_RT_ERR_CORRUPT; }
        checksum_offset = found;
        expected_hash = state_fnv1a(
            (const unsigned char *)buffer, checksum_offset);
    }
    memset(&scratch, 0, sizeof(scratch));
    reader.cursor = buffer;
    reader.end = buffer + length;

#define NEXT_LINE()                                                  \
    do {                                                             \
        line = next_line(&reader, &line_start);                      \
        if (line == NULL) { return WHOLE_RT_ERR_CORRUPT; }           \
    } while (0)

    NEXT_LINE();
    if (strcmp(line, "WHOLE_RT_STATE 1") != 0) {
        return WHOLE_RT_ERR_CORRUPT;
    }
    NEXT_LINE();
    if (split_line(line, tokens, 6) != 2 ||
        strcmp(tokens[0], "components") != 0 ||
        !parse_u64(tokens[1], &count) ||
        count > WHOLE_RT_MAX_COMPONENTS) {
        return WHOLE_RT_ERR_CORRUPT;
    }
    for (i = 0; i < count; i++) {
        char name[WHOLE_RT_NAME_MAX];
        char role[WHOLE_RT_NAME_MAX];
        uint64_t caps;
        NEXT_LINE();
        if (split_line(line, tokens, 6) != 4 ||
            strcmp(tokens[0], "C") != 0 ||
            hex_decode(tokens[1], (unsigned char *)name,
                       sizeof(name)) <= 0 ||
            hex_decode(tokens[2], (unsigned char *)role,
                       sizeof(role)) <= 0 ||
            !parse_u64(tokens[3], &caps) || caps > 0xFFFFFFFFull ||
            whole_rt_register_component(&scratch, name, role,
                                        (whole_rt_caps_t)caps) !=
                WHOLE_RT_OK) {
            return WHOLE_RT_ERR_CORRUPT;
        }
    }
    NEXT_LINE();
    {
        uint64_t next_sequence;
        if (split_line(line, tokens, 6) != 3 ||
            strcmp(tokens[0], "tasks") != 0 ||
            !parse_u64(tokens[1], &count) ||
            count > WHOLE_RT_MAX_TASKS ||
            !parse_u64(tokens[2], &next_sequence)) {
            return WHOLE_RT_ERR_CORRUPT;
        }
        scratch.next_sequence = next_sequence;
        for (i = 0; i < count; i++) {
            uint64_t id;
            uint64_t sequence;
            int32_t priority;
            char name[WHOLE_RT_NAME_MAX];
            whole_rt_task_t *task;
            uint64_t j;
            NEXT_LINE();
            if (split_line(line, tokens, 6) != 5 ||
                strcmp(tokens[0], "T") != 0 ||
                !parse_u64(tokens[1], &id) || id > 0xFFFFFFFFull ||
                !parse_i32(tokens[2], &priority) ||
                !parse_u64(tokens[3], &sequence) ||
                sequence >= next_sequence ||
                hex_decode(tokens[4], (unsigned char *)name,
                           sizeof(name)) <= 0) {
                return WHOLE_RT_ERR_CORRUPT;
            }
            for (j = 0; j < i; j++) {
                if (scratch.tasks[j].id == (uint32_t)id ||
                    scratch.tasks[j].sequence == sequence) {
                    return WHOLE_RT_ERR_CORRUPT;
                }
            }
            task = &scratch.tasks[scratch.task_count++];
            task->id = (uint32_t)id;
            task->priority = priority;
            task->sequence = sequence;
            memcpy(task->name, name, strlen(name) + 1);
        }
    }
    NEXT_LINE();
    if (split_line(line, tokens, 6) != 2 ||
        strcmp(tokens[0], "store") != 0 ||
        !parse_u64(tokens[1], &count) ||
        count > WHOLE_RT_MAX_STORE_ENTRIES) {
        return WHOLE_RT_ERR_CORRUPT;
    }
    for (i = 0; i < count; i++) {
        char store_path[WHOLE_RT_PATH_MAX];
        unsigned char data[WHOLE_RT_MAX_VALUE_BYTES + 1];
        uint64_t value_length;
        NEXT_LINE();
        if (split_line(line, tokens, 6) != 4 ||
            strcmp(tokens[0], "S") != 0 ||
            hex_decode(tokens[1], (unsigned char *)store_path,
                       sizeof(store_path)) <= 0 ||
            !parse_u64(tokens[2], &value_length) ||
            value_length > WHOLE_RT_MAX_VALUE_BYTES) {
            return WHOLE_RT_ERR_CORRUPT;
        }
        if (value_length == 0) {
            if (strcmp(tokens[3], "-") != 0) {
                return WHOLE_RT_ERR_CORRUPT;
            }
        } else if (hex_decode(tokens[3], data, sizeof(data)) !=
                   (long)value_length) {
            return WHOLE_RT_ERR_CORRUPT;
        }
        if (whole_rt_store_exists(&scratch, store_path) ||
            whole_rt_store_put(&scratch, store_path, data,
                               (size_t)value_length) != WHOLE_RT_OK) {
            return WHOLE_RT_ERR_CORRUPT;
        }
    }
    NEXT_LINE();
    {
        char expected_text[16];
        if ((size_t)(line_start - buffer) != checksum_offset ||
            split_line(line, tokens, 6) != 2 ||
            strcmp(tokens[0], "checksum") != 0) {
            return WHOLE_RT_ERR_CORRUPT;
        }
        snprintf(expected_text, sizeof(expected_text), "%08lx",
                 (unsigned long)expected_hash);
        if (strcmp(tokens[1], expected_text) != 0) {
            return WHOLE_RT_ERR_CORRUPT;
        }
    }
    NEXT_LINE();
    if (strcmp(line, "END") != 0 || reader.cursor != reader.end) {
        return WHOLE_RT_ERR_CORRUPT;
    }
#undef NEXT_LINE
    *rt = scratch; /* commit only after full validation */
    return WHOLE_RT_OK;
}
"""


def emit_c_runtime_source(graph=None):
    rows = _graph_table(graph)
    lines = [
        "/* Whole systems runtime implementation, ejected by Whole. */",
        '#include "whole_runtime.h"',
        "",
        "#include <string.h>",
        "",
    ]
    if rows:
        lines.append("/* Declared components from the graph, with bounds. */")
        for name, role, mask, bounds in rows:
            if bounds:
                lines.append(f"/* {name} ({role}) bounds: {bounds} */")
        lines.append("static const whole_rt_component_t "
                     "kDeclaredComponents[] = {")
        for name, role, mask, _bounds in rows:
            lines.append(f"    {{{_c_string(name)}, {_c_string(role)}, "
                         f"(whole_rt_caps_t){mask}u}},")
        lines += ["};", ""]
    lines += [
        "static bool copy_name(char *dst, size_t capacity,",
        "                      const char *src) {",
        "    size_t length;",
        "    if (src == NULL) { return false; }",
        "    length = strlen(src);",
        "    if (length == 0 || length >= capacity) { return false; }",
        "    memcpy(dst, src, length + 1);",
        "    return true;",
        "}",
        "",
        "static bool valid_path(const char *path) {",
        "    size_t i;",
        "    size_t length;",
        "    if (path == NULL || path[0] != '/') { return false; }",
        "    length = strlen(path);",
        "    if (length == 1 || length >= WHOLE_RT_PATH_MAX) {",
        "        return false;",
        "    }",
        "    if (path[length - 1] == '/') { return false; }",
        "    for (i = 0; i < length; i++) {",
        "        char c = path[i];",
        "        bool ok = (c >= 'a' && c <= 'z') ||",
        "                  (c >= 'A' && c <= 'Z') ||",
        "                  (c >= '0' && c <= '9') ||",
        "                  c == '/' || c == '.' || c == '_' || c == '-';",
        "        if (!ok) { return false; }",
        "        if (c == '/' && path[i + 1] == '/') { return false; }",
        "    }",
        "    /* No '.' or '..' segments: the store has no parent to escape to. */",
        "    if (strstr(path, \"/./\") != NULL ||",
        "        strstr(path, \"/../\") != NULL) {",
        "        return false;",
        "    }",
        "    if (length >= 2 && strcmp(path + length - 2, \"/.\") == 0) {",
        "        return false;",
        "    }",
        "    if (length >= 3 && strcmp(path + length - 3, \"/..\") == 0) {",
        "        return false;",
        "    }",
        "    return true;",
        "}",
        "",
        "void whole_rt_init(whole_rt_t *rt) {",
        "    if (rt == NULL) { return; }",
        "    memset(rt, 0, sizeof(*rt));",
    ]
    if rows:
        lines += [
            "    {",
            "        size_t i;",
            "        size_t count = sizeof(kDeclaredComponents) /",
            "                       sizeof(kDeclaredComponents[0]);",
            "        if (count > WHOLE_RT_MAX_COMPONENTS) {",
            "            count = WHOLE_RT_MAX_COMPONENTS;",
            "        }",
            "        for (i = 0; i < count; i++) {",
            "            rt->components[i] = kDeclaredComponents[i];",
            "        }",
            "        rt->component_count = count;",
            "    }",
        ]
    lines += [
        "}",
        "",
        "whole_rt_status_t whole_rt_register_component(",
        "        whole_rt_t *rt, const char *name, const char *role,",
        "        whole_rt_caps_t caps) {",
        "    size_t i;",
        "    whole_rt_component_t *entry;",
        "    if (rt == NULL || name == NULL || role == NULL) {",
        "        return WHOLE_RT_ERR_INVALID;",
        "    }",
        "    for (i = 0; i < rt->component_count; i++) {",
        "        if (strcmp(rt->components[i].name, name) == 0) {",
        "            return WHOLE_RT_ERR_DUPLICATE;",
        "        }",
        "    }",
        "    if (rt->component_count >= WHOLE_RT_MAX_COMPONENTS) {",
        "        return WHOLE_RT_ERR_FULL;",
        "    }",
        "    entry = &rt->components[rt->component_count];",
        "    if (!copy_name(entry->name, sizeof(entry->name), name) ||",
        "        !copy_name(entry->role, sizeof(entry->role), role)) {",
        "        return WHOLE_RT_ERR_INVALID;",
        "    }",
        "    entry->caps = caps;",
        "    rt->component_count++;",
        "    return WHOLE_RT_OK;",
        "}",
        "",
        "whole_rt_status_t whole_rt_component_caps(",
        "        const whole_rt_t *rt, const char *name,",
        "        whole_rt_caps_t *out) {",
        "    size_t i;",
        "    if (rt == NULL || name == NULL || out == NULL) {",
        "        return WHOLE_RT_ERR_INVALID;",
        "    }",
        "    for (i = 0; i < rt->component_count; i++) {",
        "        if (strcmp(rt->components[i].name, name) == 0) {",
        "            *out = rt->components[i].caps;",
        "            return WHOLE_RT_OK;",
        "        }",
        "    }",
        "    return WHOLE_RT_ERR_NOT_FOUND;",
        "}",
        "",
        "whole_rt_status_t whole_rt_check_capability(",
        "        const whole_rt_t *rt, const char *name,",
        "        whole_rt_caps_t required) {",
        "    whole_rt_caps_t held = 0;",
        "    whole_rt_status_t status =",
        "        whole_rt_component_caps(rt, name, &held);",
        "    if (status != WHOLE_RT_OK) { return status; }",
        "    if ((held & required) != required) {",
        "        return WHOLE_RT_ERR_CAPABILITY;",
        "    }",
        "    return WHOLE_RT_OK;",
        "}",
        "",
        "size_t whole_rt_component_count(const whole_rt_t *rt) {",
        "    return rt == NULL ? 0 : rt->component_count;",
        "}",
        "",
        "whole_rt_status_t whole_rt_scheduler_enqueue(",
        "        whole_rt_t *rt, uint32_t id, const char *name,",
        "        int32_t priority) {",
        "    size_t i;",
        "    whole_rt_task_t *task;",
        "    if (rt == NULL || name == NULL) {",
        "        return WHOLE_RT_ERR_INVALID;",
        "    }",
        "    for (i = 0; i < rt->task_count; i++) {",
        "        if (rt->tasks[i].id == id) {",
        "            return WHOLE_RT_ERR_DUPLICATE;",
        "        }",
        "    }",
        "    if (rt->task_count >= WHOLE_RT_MAX_TASKS) {",
        "        return WHOLE_RT_ERR_FULL;",
        "    }",
        "    task = &rt->tasks[rt->task_count];",
        "    if (!copy_name(task->name, sizeof(task->name), name)) {",
        "        return WHOLE_RT_ERR_INVALID;",
        "    }",
        "    task->id = id;",
        "    task->priority = priority;",
        "    task->sequence = rt->next_sequence++;",
        "    rt->task_count++;",
        "    return WHOLE_RT_OK;",
        "}",
        "",
        "static bool task_before(const whole_rt_task_t *a,",
        "                        const whole_rt_task_t *b) {",
        "    if (a->priority != b->priority) {",
        "        return a->priority > b->priority;",
        "    }",
        "    return a->sequence < b->sequence;",
        "}",
        "",
        "static size_t best_task_index(const whole_rt_t *rt) {",
        "    size_t i;",
        "    size_t best = 0;",
        "    for (i = 1; i < rt->task_count; i++) {",
        "        if (task_before(&rt->tasks[i], &rt->tasks[best])) {",
        "            best = i;",
        "        }",
        "    }",
        "    return best;",
        "}",
        "",
        "whole_rt_status_t whole_rt_scheduler_peek(",
        "        const whole_rt_t *rt, whole_rt_task_t *out) {",
        "    if (rt == NULL || out == NULL) {",
        "        return WHOLE_RT_ERR_INVALID;",
        "    }",
        "    if (rt->task_count == 0) { return WHOLE_RT_ERR_EMPTY; }",
        "    *out = rt->tasks[best_task_index(rt)];",
        "    return WHOLE_RT_OK;",
        "}",
        "",
        "whole_rt_status_t whole_rt_scheduler_next(",
        "        whole_rt_t *rt, whole_rt_task_t *out) {",
        "    size_t best;",
        "    if (rt == NULL || out == NULL) {",
        "        return WHOLE_RT_ERR_INVALID;",
        "    }",
        "    if (rt->task_count == 0) { return WHOLE_RT_ERR_EMPTY; }",
        "    best = best_task_index(rt);",
        "    *out = rt->tasks[best];",
        "    rt->task_count--;",
        "    rt->tasks[best] = rt->tasks[rt->task_count];",
        "    return WHOLE_RT_OK;",
        "}",
        "",
        "whole_rt_status_t whole_rt_scheduler_cancel(",
        "        whole_rt_t *rt, uint32_t id) {",
        "    size_t i;",
        "    if (rt == NULL) { return WHOLE_RT_ERR_INVALID; }",
        "    for (i = 0; i < rt->task_count; i++) {",
        "        if (rt->tasks[i].id == id) {",
        "            rt->task_count--;",
        "            rt->tasks[i] = rt->tasks[rt->task_count];",
        "            return WHOLE_RT_OK;",
        "        }",
        "    }",
        "    return WHOLE_RT_ERR_NOT_FOUND;",
        "}",
        "",
        "size_t whole_rt_scheduler_count(const whole_rt_t *rt) {",
        "    return rt == NULL ? 0 : rt->task_count;",
        "}",
        "",
        "static whole_rt_store_entry_t *find_entry(whole_rt_t *rt,",
        "                                          const char *path) {",
        "    size_t i;",
        "    for (i = 0; i < WHOLE_RT_MAX_STORE_ENTRIES; i++) {",
        "        if (rt->store[i].used &&",
        "            strcmp(rt->store[i].path, path) == 0) {",
        "            return &rt->store[i];",
        "        }",
        "    }",
        "    return NULL;",
        "}",
        "",
        "whole_rt_status_t whole_rt_store_put(",
        "        whole_rt_t *rt, const char *path, const void *data,",
        "        size_t length) {",
        "    whole_rt_store_entry_t *entry;",
        "    size_t i;",
        "    if (rt == NULL || !valid_path(path) ||",
        "        (data == NULL && length > 0) ||",
        "        length > WHOLE_RT_MAX_VALUE_BYTES) {",
        "        return WHOLE_RT_ERR_INVALID;",
        "    }",
        "    entry = find_entry(rt, path);",
        "    if (entry == NULL) {",
        "        for (i = 0; i < WHOLE_RT_MAX_STORE_ENTRIES; i++) {",
        "            if (!rt->store[i].used) {",
        "                entry = &rt->store[i];",
        "                break;",
        "            }",
        "        }",
        "        if (entry == NULL) { return WHOLE_RT_ERR_FULL; }",
        "        memset(entry, 0, sizeof(*entry));",
        "        memcpy(entry->path, path, strlen(path) + 1);",
        "        entry->used = true;",
        "        rt->store_count++;",
        "    }",
        "    if (length > 0) { memcpy(entry->data, data, length); }",
        "    entry->length = length;",
        "    return WHOLE_RT_OK;",
        "}",
        "",
        "whole_rt_status_t whole_rt_store_get(",
        "        const whole_rt_t *rt, const char *path, void *buffer,",
        "        size_t buffer_capacity, size_t *out_length) {",
        "    size_t i;",
        "    if (rt == NULL || !valid_path(path) || out_length == NULL) {",
        "        return WHOLE_RT_ERR_INVALID;",
        "    }",
        "    for (i = 0; i < WHOLE_RT_MAX_STORE_ENTRIES; i++) {",
        "        const whole_rt_store_entry_t *entry = &rt->store[i];",
        "        if (entry->used && strcmp(entry->path, path) == 0) {",
        "            *out_length = entry->length;",
        "            if (buffer == NULL ||",
        "                buffer_capacity < entry->length) {",
        "                return WHOLE_RT_ERR_INVALID;",
        "            }",
        "            if (entry->length > 0) {",
        "                memcpy(buffer, entry->data, entry->length);",
        "            }",
        "            return WHOLE_RT_OK;",
        "        }",
        "    }",
        "    return WHOLE_RT_ERR_NOT_FOUND;",
        "}",
        "",
        "whole_rt_status_t whole_rt_store_delete(whole_rt_t *rt,",
        "                                       const char *path) {",
        "    whole_rt_store_entry_t *entry;",
        "    if (rt == NULL || !valid_path(path)) {",
        "        return WHOLE_RT_ERR_INVALID;",
        "    }",
        "    entry = find_entry(rt, path);",
        "    if (entry == NULL) { return WHOLE_RT_ERR_NOT_FOUND; }",
        "    memset(entry, 0, sizeof(*entry));",
        "    rt->store_count--;",
        "    return WHOLE_RT_OK;",
        "}",
        "",
        "bool whole_rt_store_exists(const whole_rt_t *rt,",
        "                           const char *path) {",
        "    size_t i;",
        "    if (rt == NULL || !valid_path(path)) { return false; }",
        "    for (i = 0; i < WHOLE_RT_MAX_STORE_ENTRIES; i++) {",
        "        if (rt->store[i].used &&",
        "            strcmp(rt->store[i].path, path) == 0) {",
        "            return true;",
        "        }",
        "    }",
        "    return false;",
        "}",
        "",
        "size_t whole_rt_store_count(const whole_rt_t *rt) {",
        "    return rt == NULL ? 0 : rt->store_count;",
        "}",
        "",
    ]
    return "\n".join(lines) + _PERSISTENCE_C


def emit_c_runtime_probe():
    """A self-checking probe main(): scheduler order, capability
    denial, store put/get. Prints PASS lines; exits non-zero on the
    first failed assertion. Compile with the runtime and run it."""
    return r'''/* Whole systems runtime probe, ejected by Whole (rc2).
 * Asserts scheduler order, capability denial and store behaviour.
 * Prints PASS lines and exits 0, or FAIL + exit 1. */
#include "whole_runtime.h"

#include <stdio.h>
#include <string.h>

static int failures = 0;

static void expect(int condition, const char *label) {
    if (condition) {
        printf("PASS %s\n", label);
    } else {
        printf("FAIL %s\n", label);
        failures++;
    }
}

int main(void) {
    static whole_rt_t rt;
    whole_rt_task_t task;
    char buffer[64];
    size_t length = 0;

    whole_rt_init(&rt);

    /* Capability table: a driver holding io+device, nothing else. */
    expect(whole_rt_register_component(
               &rt, "ProbeDriver", "driver",
               WHOLE_RT_CAP_IO | WHOLE_RT_CAP_DEVICE) == WHOLE_RT_OK,
           "capability register");
    expect(whole_rt_check_capability(&rt, "ProbeDriver",
                                     WHOLE_RT_CAP_IO) == WHOLE_RT_OK,
           "capability allowed");
    expect(whole_rt_check_capability(
               &rt, "ProbeDriver", WHOLE_RT_CAP_NETWORK) ==
               WHOLE_RT_ERR_CAPABILITY,
           "capability denial");
    expect(whole_rt_check_capability(&rt, "Ghost", WHOLE_RT_CAP_IO) ==
               WHOLE_RT_ERR_NOT_FOUND,
           "capability unknown component");
    expect(whole_rt_register_component(&rt, "ProbeDriver", "driver",
                                       0) == WHOLE_RT_ERR_DUPLICATE,
           "capability duplicate refused");

    /* Scheduler: higher priority first, FIFO within a priority. */
    expect(whole_rt_scheduler_enqueue(&rt, 1, "low", 1) == WHOLE_RT_OK,
           "scheduler enqueue low");
    expect(whole_rt_scheduler_enqueue(&rt, 2, "high-a", 9) ==
               WHOLE_RT_OK,
           "scheduler enqueue high-a");
    expect(whole_rt_scheduler_enqueue(&rt, 3, "mid", 5) == WHOLE_RT_OK,
           "scheduler enqueue mid");
    expect(whole_rt_scheduler_enqueue(&rt, 4, "high-b", 9) ==
               WHOLE_RT_OK,
           "scheduler enqueue high-b");
    expect(whole_rt_scheduler_peek(&rt, &task) == WHOLE_RT_OK &&
               task.id == 2,
           "scheduler peek highest");
    expect(whole_rt_scheduler_next(&rt, &task) == WHOLE_RT_OK &&
               strcmp(task.name, "high-a") == 0,
           "scheduler order 1 high-a");
    expect(whole_rt_scheduler_next(&rt, &task) == WHOLE_RT_OK &&
               strcmp(task.name, "high-b") == 0,
           "scheduler order 2 high-b fifo");
    expect(whole_rt_scheduler_cancel(&rt, 3) == WHOLE_RT_OK,
           "scheduler cancel mid");
    expect(whole_rt_scheduler_next(&rt, &task) == WHOLE_RT_OK &&
               strcmp(task.name, "low") == 0,
           "scheduler order 3 low");
    expect(whole_rt_scheduler_next(&rt, &task) == WHOLE_RT_ERR_EMPTY,
           "scheduler empty");

    /* Store: put/get/overwrite/delete, traversal refused. */
    expect(whole_rt_store_put(&rt, "/tinyos/data/hello", "world", 5) ==
               WHOLE_RT_OK,
           "store put");
    memset(buffer, 0, sizeof(buffer));
    expect(whole_rt_store_get(&rt, "/tinyos/data/hello", buffer,
                              sizeof(buffer), &length) == WHOLE_RT_OK &&
               length == 5 && memcmp(buffer, "world", 5) == 0,
           "store get");
    expect(whole_rt_store_put(&rt, "/tinyos/data/hello", "again!", 6) ==
               WHOLE_RT_OK &&
               whole_rt_store_count(&rt) == 1,
           "store overwrite in place");
    expect(whole_rt_store_put(&rt, "/tinyos/../etc/passwd", "x", 1) ==
               WHOLE_RT_ERR_INVALID,
           "store traversal refused");
    expect(whole_rt_store_put(&rt, "relative/path", "x", 1) ==
               WHOLE_RT_ERR_INVALID,
           "store relative path refused");
    expect(whole_rt_store_exists(&rt, "/tinyos/data/hello"),
           "store exists");
    expect(whole_rt_store_delete(&rt, "/tinyos/data/hello") ==
               WHOLE_RT_OK &&
               !whole_rt_store_exists(&rt, "/tinyos/data/hello"),
           "store delete");
    expect(whole_rt_store_get(&rt, "/tinyos/data/hello", buffer,
                              sizeof(buffer), &length) ==
               WHOLE_RT_ERR_NOT_FOUND,
           "store get after delete");

    if (failures == 0) {
        printf("PASS all\n");
        return 0;
    }
    printf("FAIL %d assertion(s)\n", failures);
    return 1;
}
'''



def emit_c_persistence_probe():
    """Probe main(argc, argv) for state persistence across processes.

    Modes: ``save <path>`` builds state and saves it; ``load <path>``
    starts from different state, loads, and asserts components,
    scheduler order (including the restored FIFO sequence counter)
    and store bytes; ``expect-corrupt <path>`` asserts load refuses
    with WHOLE_RT_ERR_CORRUPT and leaves live state untouched.
    """
    return r"""/* Whole systems runtime persistence probe, ejected by Whole (rc3).
 * Usage: probe save|load|expect-corrupt <state-path>
 * Run save and load as separate processes to prove restart restore. */
#include "whole_runtime.h"

#include <stdio.h>
#include <string.h>

static int failures = 0;

static void expect(int condition, const char *label) {
    if (condition) {
        printf("PASS %s\n", label);
    } else {
        printf("FAIL %s\n", label);
        failures++;
    }
}

static const unsigned char kBlob[] = {0, 'W', 0, '\n', 255, '!'};

static int do_save(const char *path) {
    static whole_rt_t rt;
    whole_rt_init(&rt);
    expect(whole_rt_register_component(
               &rt, "ProbeDriver", "driver",
               WHOLE_RT_CAP_IO | WHOLE_RT_CAP_DEVICE) == WHOLE_RT_OK,
           "save register");
    expect(whole_rt_scheduler_enqueue(&rt, 1, "low", 1) == WHOLE_RT_OK,
           "save enqueue low");
    expect(whole_rt_scheduler_enqueue(&rt, 2, "high-a", 9) ==
               WHOLE_RT_OK,
           "save enqueue high-a");
    expect(whole_rt_scheduler_enqueue(&rt, 3, "high-b", 9) ==
               WHOLE_RT_OK,
           "save enqueue high-b");
    expect(whole_rt_store_put(&rt, "/tinyos/data/blob", kBlob,
                              sizeof(kBlob)) == WHOLE_RT_OK,
           "save store blob");
    expect(whole_rt_store_put(&rt, "/tinyos/data/hello", "world", 5) ==
               WHOLE_RT_OK,
           "save store hello");
    expect(whole_rt_save(&rt, path) == WHOLE_RT_OK, "save state");
    printf(failures == 0 ? "PASS saved\n" : "FAIL saved\n");
    return failures == 0 ? 0 : 1;
}

static int do_load(const char *path) {
    static whole_rt_t rt;
    whole_rt_task_t task;
    unsigned char buffer[64];
    size_t length = 0;
    whole_rt_init(&rt);
    /* Different live state: load must replace it wholesale. */
    expect(whole_rt_register_component(&rt, "Sentinel", "service", 0) ==
               WHOLE_RT_OK,
           "load sentinel register");
    expect(whole_rt_scheduler_enqueue(&rt, 99, "junk", 100) ==
               WHOLE_RT_OK,
           "load junk enqueue");
    expect(whole_rt_load(&rt, path) == WHOLE_RT_OK, "load state");
    expect(whole_rt_check_capability(&rt, "Sentinel",
                                     WHOLE_RT_CAP_IO) ==
               WHOLE_RT_ERR_NOT_FOUND,
           "load sentinel replaced");
    expect(whole_rt_check_capability(&rt, "ProbeDriver",
                                     WHOLE_RT_CAP_IO) == WHOLE_RT_OK,
           "load component restored");
    expect(whole_rt_check_capability(&rt, "ProbeDriver",
                                     WHOLE_RT_CAP_NETWORK) ==
               WHOLE_RT_ERR_CAPABILITY,
           "load capability denial restored");
    expect(whole_rt_scheduler_count(&rt) == 3, "load queue count");
    /* Enqueue at the top priority before draining: the restored
     * sequence counter must put it behind high-a/high-b (FIFO). */
    expect(whole_rt_scheduler_enqueue(&rt, 4, "late", 9) ==
               WHOLE_RT_OK,
           "load enqueue late");
    expect(whole_rt_scheduler_next(&rt, &task) == WHOLE_RT_OK &&
               strcmp(task.name, "high-a") == 0,
           "load order 1 high-a");
    expect(whole_rt_scheduler_next(&rt, &task) == WHOLE_RT_OK &&
               strcmp(task.name, "high-b") == 0,
           "load order 2 high-b fifo");
    expect(whole_rt_scheduler_next(&rt, &task) == WHOLE_RT_OK &&
               strcmp(task.name, "late") == 0,
           "load order 3 late sequence restored");
    expect(whole_rt_scheduler_next(&rt, &task) == WHOLE_RT_OK &&
               strcmp(task.name, "low") == 0,
           "load order 4 low");
    expect(whole_rt_scheduler_next(&rt, &task) == WHOLE_RT_ERR_EMPTY,
           "load queue drained");
    memset(buffer, 0, sizeof(buffer));
    expect(whole_rt_store_get(&rt, "/tinyos/data/blob", buffer,
                              sizeof(buffer), &length) == WHOLE_RT_OK &&
               length == sizeof(kBlob) &&
               memcmp(buffer, kBlob, sizeof(kBlob)) == 0,
           "load store blob bytes");
    memset(buffer, 0, sizeof(buffer));
    expect(whole_rt_store_get(&rt, "/tinyos/data/hello", buffer,
                              sizeof(buffer), &length) == WHOLE_RT_OK &&
               length == 5 && memcmp(buffer, "world", 5) == 0,
           "load store hello");
    printf(failures == 0 ? "PASS restored\n" : "FAIL restored\n");
    return failures == 0 ? 0 : 1;
}

static int do_expect_corrupt(const char *path) {
    static whole_rt_t rt;
    whole_rt_task_t task;
    char buffer[16];
    size_t length = 0;
    whole_rt_init(&rt);
    expect(whole_rt_register_component(&rt, "Sentinel", "service",
                                       WHOLE_RT_CAP_IO) == WHOLE_RT_OK,
           "corrupt sentinel register");
    expect(whole_rt_scheduler_enqueue(&rt, 7, "keep", 5) ==
               WHOLE_RT_OK,
           "corrupt enqueue keep");
    expect(whole_rt_store_put(&rt, "/keep/me", "yes", 3) ==
               WHOLE_RT_OK,
           "corrupt store keep");
    expect(whole_rt_load(&rt, path) == WHOLE_RT_ERR_CORRUPT,
           "corrupt refused");
    expect(whole_rt_check_capability(&rt, "Sentinel",
                                     WHOLE_RT_CAP_IO) == WHOLE_RT_OK,
           "corrupt state unchanged component");
    expect(whole_rt_scheduler_peek(&rt, &task) == WHOLE_RT_OK &&
               task.id == 7,
           "corrupt state unchanged queue");
    memset(buffer, 0, sizeof(buffer));
    expect(whole_rt_store_get(&rt, "/keep/me", buffer, sizeof(buffer),
                              &length) == WHOLE_RT_OK &&
               length == 3 && memcmp(buffer, "yes", 3) == 0,
           "corrupt state unchanged store");
    printf(failures == 0 ? "PASS corrupt-refused\n"
                         : "FAIL corrupt-refused\n");
    return failures == 0 ? 0 : 1;
}

int main(int argc, char **argv) {
    if (argc != 3) {
        fprintf(stderr, "usage: %s save|load|expect-corrupt <path>\n",
                argv[0]);
        return 2;
    }
    if (strcmp(argv[1], "save") == 0) { return do_save(argv[2]); }
    if (strcmp(argv[1], "load") == 0) { return do_load(argv[2]); }
    if (strcmp(argv[1], "expect-corrupt") == 0) {
        return do_expect_corrupt(argv[2]);
    }
    fprintf(stderr, "unknown mode %s\n", argv[1]);
    return 2;
}
"""



def c_runtime_files(graph=None):
    return {
        os.path.join("c", "whole_runtime.h"):
            emit_c_runtime_header(graph),
        os.path.join("c", "whole_runtime.c"):
            emit_c_runtime_source(graph),
        os.path.join("c", "whole_runtime_probe.c"):
            emit_c_runtime_probe(),
        os.path.join("c", "whole_runtime_persistence_probe.c"):
            emit_c_persistence_probe(),
    }


def write_c_runtime(graph, out_dir):
    """Write the C runtime (+ probe) under out_dir/c/. Returns paths."""
    files = c_runtime_files(graph)
    written = []
    for relative, content in files.items():
        path = os.path.join(os.fspath(out_dir), relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
        written.append(relative)
    return {"files": sorted(written)}


# ---------------------------------------------------------------------------
# Rust skeleton (structural check only: rustc absent, see docstring)
# ---------------------------------------------------------------------------

def emit_rust_runtime(graph=None):
    product = _systems._product_name(graph) if graph else "Whole"
    rows = _graph_table(graph)
    lines = [
        f"//! {product} systems runtime skeleton, ejected by Whole (rc2).",
        "//!",
        "//! `no_std`-shaped capability table, priority scheduler queue",
        "//! and in-memory store, mirroring the C runtime. This is a",
        "//! skeleton: it was structurally checked only (rustc was not",
        "//! available where it was ejected) and has no target, panic",
        "//! handler, allocator or boot path. It is not a kernel.",
        "#![no_std]",
        "",
        "/// One bit per declared Whole capability.",
        "#[derive(Clone, Copy, PartialEq, Eq, Debug)]",
        "pub struct CapabilitySet(pub u32);",
        "",
        "impl CapabilitySet {",
        "    pub const EMPTY: Self = CapabilitySet(0);",
    ]
    for cap, bit in _cap_defs(""):
        lines.append(f"    pub const {cap.upper()}: Self = "
                     f"CapabilitySet({bit});")
    lines += [
        "",
        "    pub const fn covers(self, required: CapabilitySet) -> bool {",
        "        (self.0 & required.0) == required.0",
        "    }",
        "",
        "    pub const fn union(self, other: CapabilitySet) -> Self {",
        "        CapabilitySet(self.0 | other.0)",
        "    }",
        "}",
        "",
        "#[derive(Clone, Copy, PartialEq, Eq, Debug)]",
        "pub enum WholeError {",
        "    Capability,",
        "    Invalid,",
        "    NotFound,",
        "    Full,",
        "    Empty,",
        "    Duplicate,",
        "}",
        "",
        "pub type WholeResult<T> = Result<T, WholeError>;",
        "",
        "pub struct ComponentInfo {",
        "    pub name: &'static str,",
        "    pub role: &'static str,",
        "    pub capabilities: CapabilitySet,",
        "}",
        "",
        "/// Components declared in the graph, with their capability sets.",
        "pub const COMPONENTS: &[ComponentInfo] = &[",
    ]
    for name, role, mask, bounds in rows:
        if bounds:
            lines.append(f"    // {name} bounds: {bounds}")
        lines.append(
            f"    ComponentInfo {{ name: {_c_string(name)}, "
            f"role: {_c_string(role)}, "
            f"capabilities: CapabilitySet({mask}) }},")
    lines += [
        "];",
        "",
        "/// OK when the named component holds every required capability.",
        "pub fn check_capability(name: &str, required: CapabilitySet)",
        "    -> WholeResult<()>",
        "{",
        "    let mut i = 0;",
        "    while i < COMPONENTS.len() {",
        "        if COMPONENTS[i].name == name {",
        "            if COMPONENTS[i].capabilities.covers(required) {",
        "                return Ok(());",
        "            }",
        "            return Err(WholeError::Capability);",
        "        }",
        "        i += 1;",
        "    }",
        "    Err(WholeError::NotFound)",
        "}",
        "",
        "#[derive(Clone, Copy)]",
        "pub struct Task {",
        "    pub id: u32,",
        "    pub priority: i32,",
        "    pub sequence: u64,",
        "}",
        "",
        f"pub const MAX_TASKS: usize = {MAX_TASKS};",
        "",
        "/// Priority queue: higher priority first, FIFO within priority.",
        "pub struct Scheduler {",
        "    tasks: [Option<Task>; MAX_TASKS],",
        "    count: usize,",
        "    next_sequence: u64,",
        "}",
        "",
        "impl Scheduler {",
        "    pub const fn new() -> Self {",
        "        Scheduler { tasks: [None; MAX_TASKS], count: 0,",
        "                    next_sequence: 0 }",
        "    }",
        "",
        "    pub fn enqueue(&mut self, id: u32, priority: i32)",
        "        -> WholeResult<()>",
        "    {",
        "        let mut i = 0;",
        "        while i < MAX_TASKS {",
        "            if let Some(task) = self.tasks[i] {",
        "                if task.id == id {",
        "                    return Err(WholeError::Duplicate);",
        "                }",
        "            }",
        "            i += 1;",
        "        }",
        "        if self.count >= MAX_TASKS {",
        "            return Err(WholeError::Full);",
        "        }",
        "        let task = Task { id, priority,",
        "                          sequence: self.next_sequence };",
        "        self.next_sequence += 1;",
        "        let mut slot = 0;",
        "        while slot < MAX_TASKS && self.tasks[slot].is_some() {",
        "            slot += 1;",
        "        }",
        "        self.tasks[slot] = Some(task);",
        "        self.count += 1;",
        "        Ok(())",
        "    }",
        "",
        "    pub fn next(&mut self) -> WholeResult<Task> {",
        "        let mut best: Option<usize> = None;",
        "        let mut i = 0;",
        "        while i < MAX_TASKS {",
        "            if let Some(task) = self.tasks[i] {",
        "                let better = match best {",
        "                    None => true,",
        "                    Some(b) => {",
        "                        let current = self.tasks[b].unwrap();",
        "                        task.priority > current.priority",
        "                            || (task.priority == current.priority",
        "                                && task.sequence < current.sequence)",
        "                    }",
        "                };",
        "                if better {",
        "                    best = Some(i);",
        "                }",
        "            }",
        "            i += 1;",
        "        }",
        "        match best {",
        "            None => Err(WholeError::Empty),",
        "            Some(index) => {",
        "                let task = self.tasks[index].take().unwrap();",
        "                self.count -= 1;",
        "                Ok(task)",
        "            }",
        "        }",
        "    }",
        "",
        "    pub fn count(&self) -> usize {",
        "        self.count",
        "    }",
        "}",
        "",
        f"pub const MAX_STORE_ENTRIES: usize = {MAX_STORE_ENTRIES};",
        f"pub const MAX_VALUE_BYTES: usize = {MAX_VALUE_BYTES};",
        "",
        "#[derive(Clone, Copy)]",
        "struct StoreEntry {",
        "    path: &'static str,",
        "    data: [u8; MAX_VALUE_BYTES],",
        "    length: usize,",
        "}",
        "",
        "/// Filesystem-shaped in-memory store (paths are &'static str in",
        "/// this skeleton; a real store owns its path storage).",
        "pub struct Store {",
        "    entries: [Option<StoreEntry>; MAX_STORE_ENTRIES],",
        "    count: usize,",
        "}",
        "",
        "impl Store {",
        "    pub const fn new() -> Self {",
        "        Store { entries: [None; MAX_STORE_ENTRIES], count: 0 }",
        "    }",
        "",
        "    pub fn put(&mut self, path: &'static str, data: &[u8])",
        "        -> WholeResult<()>",
        "    {",
        "        if !path.starts_with('/') || data.len() > MAX_VALUE_BYTES {",
        "            return Err(WholeError::Invalid);",
        "        }",
        "        let mut free: Option<usize> = None;",
        "        let mut i = 0;",
        "        while i < MAX_STORE_ENTRIES {",
        "            match self.entries[i] {",
        "                Some(entry) if entry.path == path => {",
        "                    let mut updated = entry;",
        "                    updated.data[..data.len()].copy_from_slice(data);",
        "                    updated.length = data.len();",
        "                    self.entries[i] = Some(updated);",
        "                    return Ok(());",
        "                }",
        "                None => {",
        "                    if free.is_none() {",
        "                        free = Some(i);",
        "                    }",
        "                }",
        "                _ => {}",
        "            }",
        "            i += 1;",
        "        }",
        "        match free {",
        "            None => Err(WholeError::Full),",
        "            Some(index) => {",
        "                let mut entry = StoreEntry {",
        "                    path,",
        "                    data: [0; MAX_VALUE_BYTES],",
        "                    length: data.len(),",
        "                };",
        "                entry.data[..data.len()].copy_from_slice(data);",
        "                self.entries[index] = Some(entry);",
        "                self.count += 1;",
        "                Ok(())",
        "            }",
        "        }",
        "    }",
        "",
        "    pub fn get(&self, path: &str) -> WholeResult<&[u8]> {",
        "        let mut i = 0;",
        "        while i < MAX_STORE_ENTRIES {",
        "            if let Some(entry) = &self.entries[i] {",
        "                if entry.path == path {",
        "                    return Ok(&entry.data[..entry.length]);",
        "                }",
        "            }",
        "            i += 1;",
        "        }",
        "        Err(WholeError::NotFound)",
        "    }",
        "",
        "    pub fn count(&self) -> usize {",
        "        self.count",
        "    }",
        "}",
        "",
    ]
    return "\n".join(lines)


_RUST_REQUIRED = (
    "#![no_std]", "pub struct CapabilitySet", "pub enum WholeError",
    "pub const COMPONENTS", "pub fn check_capability",
    "pub struct Scheduler", "pub struct Store",
    "WholeError::Capability", "not a kernel",
)


def validate_rust_skeleton(text):
    """Structural shape check for the Rust skeleton. NOT a compile:
    rustc was absent where this was built. Returns problem strings
    (empty = shape is sane): balanced delimiters outside strings and
    comments, required items present, no ``std::`` paths."""
    problems = []
    for needle in _RUST_REQUIRED:
        if needle not in text:
            problems.append(f"missing required item: {needle}")
    if re.search(r"\bstd::", text):
        problems.append("std:: path in a no_std skeleton")
    if "fn main" in text:
        problems.append("fn main in a library skeleton")
    pairs = {"(": ")", "[": "]", "{": "}"}
    closers = {v: k for k, v in pairs.items()}
    stack = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end < 0:
                problems.append("unterminated block comment")
                break
            i = end + 2
        elif ch == '"':
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\":
                    i += 1
                i += 1
            if i >= n:
                problems.append("unterminated string")
                break
            i += 1
        elif ch == "'" and i + 2 < n and text[i + 2] == "'" \
                and text[i + 1] != "\\":
            i += 3  # char literal, not a lifetime
        elif ch in pairs:
            stack.append(ch)
            i += 1
        elif ch in closers:
            if not stack or stack[-1] != closers[ch]:
                problems.append(f"unbalanced {ch!r} at offset {i}")
                break
            stack.pop()
            i += 1
        else:
            i += 1
    if stack:
        problems.append(f"unclosed delimiters: {''.join(stack)}")
    return problems


CLI_WIRING = '''\
# Coordinator: add "systems-runtime" to cli.py choices; dispatch:
#   from .c_runtime import write_c_runtime, emit_rust_runtime
#   graph = _load(args.file, args.registry)  # check + systems-check first
#   result = write_c_runtime(graph, args.out or "dist-systems")
#   also write rust/src/runtime.rs = emit_rust_runtime(graph)
#   print(json.dumps(result, indent=2))
# Rust note for help text: skeleton, structural check only (no rustc).
# rc3: write_c_runtime also emits c/whole_runtime_persistence_probe.c
# (save|load|expect-corrupt <state-path>); no CLI change needed.
'''
