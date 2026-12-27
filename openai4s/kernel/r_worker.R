# Persistent R kernel worker for openai4s.
#
# Speaks the SAME JSON-per-line frame protocol as kernel/worker.py, driven by
# the same host-side manager (kernel/manager.py) — the R sibling of the python
# worker, so the host executes exactly two kinds of instructions: python cells
# and R cells.
#
# fd discipline (the shell-redirection equivalent of worker.py's dup2 swap —
# see kernel/r_kernel.py, which spawns this file as
#   sh -c 'exec "$0" --vanilla "$1" 3>&1 4<&0 </dev/null 1>&2' Rscript r_worker.R):
#   protocol OUT  = fd 3  (the pipe the manager reads)
#   protocol IN   = fd 4  (the pipe the manager writes)
#   fd 0          = /dev/null  (user code reading stdin cannot eat frames)
#   fd 1          = aliased to stderr (stray C-level prints never hit the wire)
#
# Frames handled: {"type":"execute","id":...,"code":...,"sink_out":...,
# "sink_err":...} -> one {"type":"response", id, sink_capture, stdout, stderr,
#  error, interrupted, trace:{error_lineno,error_call}, guards:{},
#  files_read:[], usage:{wall_s,cpu_s,peak_rss_kb}} per cell (identical result
# contract to worker.py); {"type":"shutdown"} exits.
#
# The two `sink_*` paths are fifos the HOST drains, and they are required: this
# worker refuses an execute frame without them rather than running the cell
# uncaptured. `stdout`/`stderr` therefore leave here empty and `sink_capture`
# tells the manager to fill them from what it read. Why the capture moved out
# of this file at all is in .oai4s_run and in kernel/sink_drain.py.
# This ANALYSIS kernel never emits host_call frames — there is no `host` object
# in R; completion (host.submit_output) stays on the python control plane.
#
# Inbound JSON is parsed with jsonlite (pinned in envs/r.yml). Outbound JSON is
# hand-escaped so a jsonlite-less R still reports a clean, structured error.
#
# Nothing below is a .GlobalEnv binding. Cells evaluate in .GlobalEnv, and this
# worker used to keep its read loop, its helpers, its protocol connections and
# its lineage controller there too -- so `rm(list = ls(all.names = TRUE))`, an
# ordinary R idiom, deleted the worker out from under the cell that ran it
# (`lockBinding` does not stop `rm`), and the Variable Inspector listed the
# loop's own `line` and `outcome` as user variables. The whole file therefore
# runs inside ONE private environment, the R counterpart of worker.py keeping
# user code in `_NS` rather than in its own module globals. Its parent is
# .GlobalEnv on purpose: a helper that prints a cell's value or reads a
# condition's message dispatches S3 methods from its calling environment, and
# a user's own `print.myclass` must keep being found exactly as it was when
# these helpers were globals. The quit()/q() guards are the one thing a cell
# must resolve by name, and they sit on the search path (see below), not in
# .GlobalEnv either. The body is deliberately not re-indented.
local({
.oai4s_private <- environment()

# 1MB head cap (worker.py parity). The two captured streams are now bounded by
# the host at the same number (kernel/sink_drain.CAP_BYTES); what is left for
# this constant is the one string R itself produces — an error message, which
# never travels through a sink.
.oai4s_MAX_OUTPUT <- 1000000L

# Hard backstop for one outbound frame, whatever it carries — the sibling of
# worker.py's `_MAX_FRAME_BYTES`, which this side simply did not have, so an
# oversized response was written and the manager's readline() materialised it
# whole. Derived from the SAME numbers rather than hand-picked, so the two
# workers cannot drift into different contracts: worst-case JSON expansion
# (6 bytes for a control-character escape) times the three independently
# capped stdout/stderr/error fields, plus room for the rest of the frame.
.oai4s_MAX_FRAME_BYTES <- 6L * 3L * .oai4s_MAX_OUTPUT + 2000000L

.oai4s_or <- function(a, b) if (is.null(a) || length(a) == 0L) b else a

# --- outbound JSON (dependency-free) ----------------------------------------

.oai4s_esc <- function(s) {
  if (is.null(s) || length(s) == 0L) return('""')
  s <- paste(as.character(s), collapse = "\n")
  # Force VALID UTF-8 before escaping: sink text slurped with useBytes=TRUE can
  # carry latin-1/binary bytes, on which a plain gsub raises 'input string is
  # invalid in this locale' — an uncaught error here used to kill the worker.
  # iconv(sub="byte") replaces invalid bytes with visible <xx> escapes.
  s2 <- tryCatch(iconv(s, from = "", to = "UTF-8", sub = "byte"),
                 error = function(e) NA_character_)
  if (is.na(s2)) {
    s2 <- tryCatch(iconv(s, from = "latin1", to = "UTF-8", sub = "byte"),
                   error = function(e) NA_character_)
  }
  s <- if (is.na(s2)) "(unrepresentable output)" else s2
  s <- gsub("\\", "\\\\", s, fixed = TRUE, useBytes = TRUE)
  s <- gsub('"', '\\"', s, fixed = TRUE, useBytes = TRUE)
  s <- gsub("\n", "\\n", s, fixed = TRUE, useBytes = TRUE)
  s <- gsub("\r", "\\r", s, fixed = TRUE, useBytes = TRUE)
  s <- gsub("\t", "\\t", s, fixed = TRUE, useBytes = TRUE)
  for (i in c(1:8, 11L, 12L, 14:31)) {
    s <- gsub(intToUtf8(i), sprintf("\\u%04x", i), s, fixed = TRUE, useBytes = TRUE)
  }
  paste0('"', s, '"')
}

.oai4s_num <- function(x, digits = 4L) {
  if (is.null(x) || length(x) == 0L || is.na(x)) return("0")
  # explicit marks: a user cell running options(OutDec=",") must not turn
  # every usage number into invalid JSON ("wall_s":0,0049) for the session
  formatC(as.numeric(x), format = "f", digits = digits, mode = "double",
          big.mark = "", decimal.mark = ".")
}

.oai4s_string_array <- function(values) {
  if (is.null(values) || length(values) == 0L) return("[]")
  encoded <- vapply(as.character(values), .oai4s_esc, character(1))
  paste0("[", paste(encoded, collapse = ","), "]")
}

# exactly ONE response frame per execute frame: the manager returns on the
# FIRST response it reads, so a duplicate would desync the NEXT cell
.oai4s_responded <- FALSE

.oai4s_write_frame <- function(json) {
  ok <- tryCatch({
    writeLines(json, .oai4s_out, useBytes = TRUE)
    flush(.oai4s_out)
    TRUE
  }, error = function(e) FALSE)
  if (!ok) {
    # user code closed our connection (closeAllConnections() is a common
    # sink-recovery idiom) — the raw process fd 3 is still open: reopen once
    con <- tryCatch(file("/dev/fd/3", open = "wt"), error = function(e) NULL)
    if (!is.null(con)) {
      .oai4s_out <<- con
      ok <- tryCatch({
        writeLines(json, .oai4s_out, useBytes = TRUE)
        flush(.oai4s_out)
        TRUE
      }, error = function(e) FALSE)
    }
  }
  invisible(ok)
}

.oai4s_respond <- function(id, stdout_txt, stderr_txt, error, interrupted,
                           lineno, callname, wall, cpu, rss,
                           sink_capture = FALSE, files_read = character(0)) {
  json <- paste0(
    '{"type":"response","id":', .oai4s_esc(id),
    ',"sink_capture":', if (isTRUE(sink_capture)) "true" else "false",
    ',"stdout":', .oai4s_esc(stdout_txt),
    ',"stderr":', .oai4s_esc(stderr_txt),
    ',"error":', if (is.null(error)) "null" else .oai4s_esc(error),
    ',"interrupted":', if (isTRUE(interrupted)) "true" else "false",
    ',"trace":{"error_lineno":',
    if (is.null(lineno)) "null" else sprintf("%d", as.integer(lineno)),
    ',"error_call":', if (is.null(callname)) "null" else .oai4s_esc(callname),
    '},"guards":{},"files_read":', .oai4s_string_array(files_read),
    ',"usage":{"wall_s":', .oai4s_num(wall),
    ',"cpu_s":', .oai4s_num(cpu),
    ',"peak_rss_kb":',
    if (is.null(rss)) "null" else sprintf("%d", as.integer(rss)),
    "}}"
  )
  if (nchar(json, type = "bytes") > .oai4s_MAX_FRAME_BYTES) {
    # worker.py's contract, kept here too: a DROPPED response leaves the
    # manager blocked on an id that never arrives, which reads to the user as a
    # hang rather than as a refusal. So the replacement keeps the type and the
    # id, drops the payload, and says what happened. The caps above are what
    # stop this being reached; this is what stops the next unbounded field
    # being a hang instead of a message.
    json <- paste0(
      '{"type":"response","id":', .oai4s_esc(id),
      # Still true, and still the host's to fill: the payload this drops is
      # the error string, not the cell's output.
      ',"sink_capture":', if (isTRUE(sink_capture)) "true" else "false",
      ',"stdout":"","stderr":"","error":',
      .oai4s_esc(sprintf(
        "R kernel dropped an oversized response frame (>%d bytes)",
        .oai4s_MAX_FRAME_BYTES
      )),
      ',"interrupted":', if (isTRUE(interrupted)) "true" else "false",
      ',"trace":{"error_lineno":null,"error_call":null},"guards":{}',
      ',"files_read":[]',
      ',"usage":{"wall_s":', .oai4s_num(wall),
      ',"cpu_s":', .oai4s_num(cpu),
      ',"peak_rss_kb":',
      if (is.null(rss)) "null" else sprintf("%d", as.integer(rss)),
      "}}"
    )
  }
  .oai4s_responded <<- TRUE
  .oai4s_write_frame(json)
}

# --- capture helpers ---------------------------------------------------------

.oai4s_cap_message <- function(s) {
  # Bound a string R ITSELF produced — an error message — before it is pasted
  # into anything larger.
  #
  # The two captured streams are bounded by the host that drains them, but the
  # error string never travels that way: a cell doing stop(strrep("x", 2e8))
  # built a 200 MB message, pasted it into a bigger one, escaped it character
  # by character in .oai4s_esc, and put the result on the wire. worker.py caps
  # its error; this did not.
  #
  # Cut in CHARACTERS, and the marker says so rather than borrowing the byte
  # wording the host's stream cap uses. charToRaw() allocates a raw vector as
  # large as the whole string, which is precisely the allocation being avoided
  # here; substr() is safe on a string R constructed because R made it valid,
  # and the raw path stays as the fallback for one it did not.
  if (is.null(s) || length(s) == 0L) return("")
  s <- paste(as.character(s), collapse = "\n")
  n <- tryCatch(nchar(s, type = "chars"), error = function(e) NA_integer_)
  if (is.na(n)) n <- nchar(s, type = "bytes")
  if (n <= .oai4s_MAX_OUTPUT) return(s)
  head <- tryCatch(substr(s, 1L, .oai4s_MAX_OUTPUT), error = function(e) NULL)
  if (is.null(head)) head <- rawToChar(charToRaw(s)[seq_len(.oai4s_MAX_OUTPUT)])
  paste0(head, sprintf("\n...(truncated at %d characters)", .oai4s_MAX_OUTPUT))
}

.oai4s_deparse1 <- function(cl) {
  # deparse() renders the WHOLE call before anything looks at the result, so
  # `deparse(cl)[1]` threw away every line but the first only after paying for
  # all of them — a call quoting a large literal cost its own size right here.
  # nlines stops the deparser after one line and width.cutoff bounds that line.
  tryCatch(deparse(cl, nlines = 1L, width.cutoff = 500L)[1],
           error = function(e) "<call>")
}

.oai4s_rss_kb <- function() {
  status <- "/proc/self/status"
  if (file.exists(status)) {
    lines <- tryCatch(readLines(status, warn = FALSE), error = function(e) character(0))
    hw <- grep("^VmHWM:", lines, value = TRUE)
    if (length(hw) == 1L) {
      kb <- suppressWarnings(as.integer(gsub("[^0-9]", "", hw)))
      if (!is.na(kb)) return(kb)
    }
  }
  # NULL, not 0L. `0` is a measurement -- "this cell used no memory" -- and it
  # is one this worker cannot make: there is no /proc on macOS, which is the
  # platform this project is developed on, so every R cell reported a peak RSS
  # of zero and the usage row said so. Absent is the true answer, and the
  # column is nullable precisely so it can be given.
  #
  # The Linux value is left as VmHWM deliberately, and it is worth naming what
  # that is: a process-lifetime high-water mark, not a per-cell peak. One
  # memory-hungry cell raises the number every later cell reports. Resetting it
  # per cell needs /proc/self/clear_refs and a Linux run to verify, so it is
  # recorded rather than guessed at from here.
  NULL
}

.oai4s_unwind_sinks <- function() {
  tryCatch({
    while (sink.number() > 0L) sink()
  }, error = function(e) NULL)
  tryCatch({
    while (sink.number(type = "message") != 2L) sink(type = "message")
  }, error = function(e) NULL)
}

# --- when a stop may be raised -----------------------------------------------

# R only notes that a SIGINT has come. It raises it at a later check, about one
# in a thousand steps, and for a signal that reached an idle worker that was in
# the next request: the cell answered "Interrupted" without having run, or its
# request was dropped together with the signal and the host waited for an
# answer that never came. So interrupts are suspended, except while a cell's
# own code runs, printing included. A signal that comes earlier in a cell waits
# until that code runs; one that comes between two cells is dropped before the
# next request (.oai4s_main). worker.py keeps the same rules with
# `_in_user_code` and `_sigint_pending`.
#
# Base R has these two functions since 3.5.0. On an older R nothing is
# suspended, and a signal between two cells can still cost the next one.
.oai4s_allow_interrupts <- get0("allowInterrupts", baseenv(),
                                ifnotfound = identity)
.oai4s_suspend_interrupts <- get0("suspendInterrupts", baseenv(),
                                  ifnotfound = identity)

# --- actual file-read observation -------------------------------------------

# R has no CPython-style audit hook.  Static source scanning is not evidence:
# a path in ``if (FALSE) read.csv(...)`` was never read.  Instead, trace the
# small base I/O boundary that the common readers cross and record only while a
# Cell is actually evaluating.  No user binding in .GlobalEnv is shadowed or
# replaced; the private controller is locked before the first request.  Each
# tracer embeds the locked controller object itself (bquote) instead of
# naming it: the traced readers live in base/utils, and a tracer that looked
# the controller up through .GlobalEnv made every later read.csv() raise once
# a cell had cleared that environment.
.oai4s_lineage <- evalq({
  state <- new.env(parent = emptyenv())
  state$active <- FALSE
  state$recording <- FALSE
  state$paths <- character(0)
  state$root <- normalizePath(getwd(), winslash = "/", mustWork = TRUE)
  state$installed <- FALSE
  state$fread_installed <- FALSE

  record <- function(value) {
    if (!isTRUE(state$active) || isTRUE(state$recording)) return(invisible(NULL))
    if (!is.character(value) || length(value) != 1L || is.na(value) || !nzchar(value)) {
      return(invisible(NULL))
    }
    # Remote/resource identifiers are not workspace files.  A connection
    # object is rejected by the character check above.
    if (grepl("^(https?|ftp|s3)://", value, ignore.case = TRUE)) {
      return(invisible(NULL))
    }
    state$recording <- TRUE
    on.exit({ state$recording <- FALSE }, add = TRUE)
    resolved <- tryCatch(
      normalizePath(value, winslash = "/", mustWork = TRUE),
      error = function(e) NULL,
      warning = function(w) NULL
    )
    if (is.null(resolved) || length(resolved) != 1L) return(invisible(NULL))
    root <- state$root
    prefix <- if (identical(root, "/")) "/" else paste0(root, "/")
    if (identical(resolved, root) || !startsWith(resolved, prefix)) {
      return(invisible(NULL))
    }
    relative <- substring(resolved, nchar(prefix, type = "chars") + 1L)
    if (!nzchar(relative) || nchar(relative, type = "chars") > 1024L) {
      return(invisible(NULL))
    }
    if (!(relative %in% state$paths) && length(state$paths) < 256L) {
      state$paths <- c(state$paths, relative)
    }
    invisible(NULL)
  }

  trace_one <- function(name, tracer, where = baseenv()) {
    tryCatch({
      suppressMessages(suppressWarnings(
        trace(name, exit = tracer, where = where, print = FALSE)
      ))
      TRUE
    }, error = function(e) FALSE)
  }

  install_fread <- function() {
    if (isTRUE(state$fread_installed) || !("data.table" %in% loadedNamespaces())) {
      return(invisible(FALSE))
    }
    tracer <- bquote(.(api)$record(
      if (!missing(file) && !is.null(file)) file else input
    ))
    namespace <- asNamespace("data.table")
    traced <- trace_one("fread", tracer, where = namespace)
    attached <- tryCatch(as.environment("package:data.table"), error = function(e) NULL)
    if (!is.null(attached)) traced <- trace_one("fread", tracer, where = attached) || traced
    state$fread_installed <- traced
    invisible(traced)
  }

  api <- new.env(parent = baseenv())
  api$begin <- function() {
    # Loading an optional package solely to observe it would change Cell
    # semantics.  If data.table was explicitly loaded by an earlier Cell,
    # instrument its next real fread call; otherwise omit it conservatively.
    install_fread()
    state$paths <- character(0)
    state$recording <- FALSE
    state$active <- TRUE
    invisible(NULL)
  }
  api$finish <- function() {
    state$active <- FALSE
    paths <- state$paths
    state$paths <- character(0)
    state$recording <- FALSE
    paths
  }
  api$record <- record
  api$install <- function() {
    if (isTRUE(state$installed)) return(invisible(TRUE))
    # Trace actual reader invocation, not source strings.  Do not wrap
    # base::file itself: that constructor owns the private /dev/fd protocol
    # recovery path, and provenance must never perturb transport semantics.
    trace_one("readLines", bquote(.(api)$record(con)))
    trace_one("readRDS", bquote(.(api)$record(file)))
    trace_one("load", bquote(.(api)$record(file)))
    trace_one("scan", bquote(.(api)$record(file)))
    utils_namespace <- asNamespace("utils")
    utils_attached <- tryCatch(
      as.environment("package:utils"), error = function(e) NULL
    )
    for (name in c("read.table", "read.csv", "read.csv2",
                   "read.delim", "read.delim2")) {
      tracer <- bquote({
        if (!missing(file)) .(api)$record(file)
      })
      trace_one(name, tracer, where = utils_namespace)
      if (!is.null(utils_attached)) trace_one(name, tracer, where = utils_attached)
    }
    state$installed <- TRUE
    invisible(TRUE)
  }
  lockEnvironment(api, bindings = TRUE)
  api
}, envir = new.env(parent = baseenv()))
lockBinding(".oai4s_lineage", .oai4s_private)

# --- one cell ----------------------------------------------------------------

.oai4s_run <- function(code, id, sink_out, sink_msg) {
  # The two streams go to fifos the HOST drains, not to tempfiles this worker
  # reads back.
  #
  # R gives no hook inside a single top-level expression -- it is single
  # threaded, addTaskCallback does not fire mid-expression, and a connection
  # callback cannot be written in R -- so every bound this side could enforce
  # only ran *between* expressions. One expression printing 300 MB wrote all
  # 300 MB to a tempfile (a tmpfs on much of Linux, so RAM) and this worker
  # then read 1 MB of it and discarded the rest. A reader on the other end of
  # a pipe bounds the writer instead of auditing it afterwards: it keeps the
  # first cap bytes and drops the rest as they arrive, and the same cell now
  # materialises nothing. kernel/sink_drain.py records what was measured.
  #
  # blocking = TRUE is load-bearing. R's fifo() defaults to non-blocking, and
  # a non-blocking writer silently drops everything that does not fit the pipe
  # buffer -- measured at 1.5 MB retained out of 300 MB written, with no error
  # and status 0. Blocking makes the host's reader the thing that paces the
  # cell, which is the whole design.
  out_con <- fifo(sink_out, open = "wb", blocking = TRUE)
  msg_con <- fifo(sink_msg, open = "wb", blocking = TRUE)
  # A cell closes its plots and both fifos at the end of this function. An
  # error in the worker's own code skips that end, so they are closed here: the
  # host waits seconds for each fifo that stays open, and a plot that does ends
  # up in the next cell.
  output_open <- TRUE
  on.exit({
    if (output_open) {
      .oai4s_close_plots()
      .oai4s_unwind_sinks()
      tryCatch(close(out_con), error = function(e) NULL)
      tryCatch(close(msg_con), error = function(e) NULL)
    }
  }, add = TRUE)
  sink(out_con, type = "output")
  sink(msg_con, type = "message")

  err <- NULL; lineno <- NULL; callname <- NULL; interrupted <- FALSE
  files_read <- character(0); observing_reads <- TRUE
  .oai4s_plots$cell <- .oai4s_plots$cell + 1L
  t0 <- Sys.time(); p0 <- proc.time()
  .oai4s_lineage$begin()
  on.exit({
    if (isTRUE(observing_reads)) .oai4s_lineage$finish()
  }, add = TRUE)

  parsed <- tryCatch(parse(text = code, keep.source = TRUE), error = function(e) e)
  if (inherits(parsed, "error")) {
    msg <- conditionMessage(parsed)
    err <- paste0("ParseError: ", .oai4s_cap_message(msg))
    m <- regmatches(msg, regexec("<text>:([0-9]+):", msg))[[1]]
    if (length(m) == 2L) lineno <- suppressWarnings(as.integer(m[2]))
  } else {
    srcrefs <- attr(parsed, "srcref")
    # A stop is caught around the whole loop, not around eval() alone. It can
    # also come while a value is printed -- a ggplot is drawn only then -- or
    # between two expressions, and the cell has to end in the same way.
    tryCatch(.oai4s_allow_interrupts(for (i in seq_along(parsed)) {
      state <- tryCatch(
        list(kind = "ok", v = withCallingHandlers(
          withVisible(eval(parsed[[i]], globalenv())),
          # print the warning WITHOUT this eval frame leaking into its call
          warning = function(w) {
            message("Warning: ", conditionMessage(w))
            invokeRestart("muffleWarning")
          }
        )),
        error = function(e) list(kind = "error", e = e)
      )
      if (identical(state$kind, "error")) {
        e <- state$e
        cl <- conditionCall(e)
        err <- paste0(
          "Error",
          if (!is.null(cl)) paste0(" in ", .oai4s_deparse1(cl)) else "",
          ": ", .oai4s_cap_message(conditionMessage(e))
        )
        if (!is.null(srcrefs) && length(srcrefs) >= i && !is.null(srcrefs[[i]])) {
          lineno <- suppressWarnings(as.integer(srcrefs[[i]][1]))
        }
        if (!is.null(cl)) {
          callname <- tryCatch(deparse(cl[[1]])[1], error = function(e2) NULL)
        }
        break
      }
      if (isTRUE(state$v$visible)) {
        tryCatch(print(state$v$value), error = function(e) {
          message("print failed: ", conditionMessage(e))
        })
      }
      # Flushed between top-level expressions so a chatty multi-statement cell
      # reaches the host as it goes. It is no longer the only cadence the host
      # gets -- the drain sees bytes the moment R's connection buffer empties,
      # inside an expression as well -- but an expression that ends without
      # filling that buffer would otherwise sit here until the next one did.
      tryCatch(flush(out_con), error = function(e) NULL)
    }), interrupt = function(e) {
      interrupted <<- TRUE
      err <<- "Interrupted"
    })
  }

  files_read <- .oai4s_lineage$finish()
  observing_reads <- FALSE

  # Written to disk now, inside the cell, so the host sees the PNGs among the
  # files this cell wrote; a dev.off() message still lands in its sinks.
  .oai4s_close_plots()
  .oai4s_unwind_sinks()
  # Closed BEFORE the response frame, so that by the time the host learns the
  # cell is over the fifos are already at EOF and its readers end on that
  # rather than on the grace period they fall back to. Only the fallback is
  # load-bearing for correctness -- moving these two lines below the respond
  # keeps the output, because R closes microseconds later and the reader is
  # still waiting. Stated that way because a mutation proved it: swapping the
  # order changes nothing a test can see, and a comment claiming otherwise
  # would be describing a guarantee this code does not make.
  tryCatch(close(out_con), error = function(e) NULL)
  tryCatch(close(msg_con), error = function(e) NULL)
  output_open <- FALSE

  wall <- as.numeric(difftime(Sys.time(), t0, units = "secs"))
  dp <- proc.time() - p0
  cpu <- sum(dp[c("user.self", "sys.self", "user.child", "sys.child")], na.rm = TRUE)

  # Empty, and `sink_capture` says why: the host holds this cell's output and
  # fills both fields in. A worker that does not set the flag keeps its own.
  .oai4s_respond(id, "", "", err, interrupted, lineno, callname,
                 wall, cpu, .oai4s_rss_kb(), sink_capture = TRUE,
                 files_read = files_read)
}

# --- read-only variable inspection ------------------------------------------

# Keep inspection code outside the user namespace's lexical lookup chain.
# Every helper resolves only base functions, and the environment/bindings are
# locked before the first Cell runs.  The protocol writer is captured now so a
# later user variable with the same name is never called by the inspector.
.oai4s_inspector <- new.env(parent = baseenv())
.oai4s_inspector$write_frame <- .oai4s_write_frame
evalq({
  sample_items <- 12L

  esc <- function(s) {
    if (is.null(s) || length(s) == 0L) return('""')
    s <- paste(as.character(s), collapse = "\n")
    s2 <- tryCatch(iconv(s, from = "", to = "UTF-8", sub = "byte"),
                   error = function(e) NA_character_)
    s <- if (is.na(s2)) "(unrepresentable)" else s2
    s <- gsub("\\", "\\\\", s, fixed = TRUE, useBytes = TRUE)
    s <- gsub('"', '\\"', s, fixed = TRUE, useBytes = TRUE)
    s <- gsub("\n", "\\n", s, fixed = TRUE, useBytes = TRUE)
    s <- gsub("\r", "\\r", s, fixed = TRUE, useBytes = TRUE)
    s <- gsub("\t", "\\t", s, fixed = TRUE, useBytes = TRUE)
    for (i in c(1:8, 11L, 12L, 14:31)) {
      s <- gsub(intToUtf8(i), sprintf("\\u%04x", i), s, fixed = TRUE, useBytes = TRUE)
    }
    paste0('"', s, '"')
  }

  bounded <- function(s, n = 240L) {
    if (is.na(s)) return("NA")
    s <- enc2utf8(s)
    if (nchar(s, type = "chars") <= n) s else paste0(substr(s, 1L, n - 1L), "…")
  }

  scalar_token <- function(value) {
    if (is.object(value) || length(value) != 1L) return(NULL)
    kind <- typeof(value)
    if (identical(kind, "logical")) {
      if (is.na(value)) return("logical:NA")
      return(if (isTRUE(value)) "logical:true" else "logical:false")
    }
    if (identical(kind, "integer")) {
      return(if (is.na(value)) "integer:NA" else paste0("integer:", as.character(value)))
    }
    if (identical(kind, "double")) {
      if (is.nan(value)) return("double:NaN")
      if (is.na(value)) return("double:NA")
      if (is.infinite(value)) return(if (value > 0) "double:+Inf" else "double:-Inf")
      return(paste0("double:", sprintf("%.17g", value)))
    }
    if (identical(kind, "character")) {
      return(if (is.na(value)) "character:NA" else paste0("character:", bounded(value, 128L)))
    }
    if (identical(kind, "raw")) return(paste0("raw:", paste(sprintf("%02x", as.integer(value)), collapse = "")))
    NULL
  }

  scalar_preview <- function(value) {
    token <- scalar_token(value)
    if (is.null(token)) return(NULL)
    kind <- typeof(value)
    if (identical(kind, "character")) return(if (is.na(value)) "NA" else bounded(value))
    if (identical(kind, "raw")) return(paste0("0x", paste(sprintf("%02x", as.integer(value)), collapse = "")))
    sub("^[^:]+:", "", token)
  }

  fingerprint <- function(token) {
    # A bounded deterministic fingerprint without R serialization APIs,
    # object methods, attributes, files, or optional packages.
    ints <- utf8ToInt(bounded(token, 4096L))
    h <- 5381
    for (code in ints) h <- (h * 33 + code) %% 2147483647
    sprintf("%08x", as.integer(h))
  }

  binding_value <- function(name) {
    env <- globalenv()
    if (bindingIsActive(name, env)) {
      return(list(active = TRUE, value = NULL, lazy = FALSE))
    }
    # substitute() is tried first because it is the only thing here that can
    # see an unforced promise without running it.  On builds where it exposes
    # a promise's body we get a language object back and stop right there.
    symbol <- as.name(name)
    call <- as.call(list(as.name("substitute"), symbol, env))
    probed <- eval(call, baseenv())
    if (is.language(probed) && !is.symbol(probed)) {
      return(list(active = FALSE, value = probed, lazy = TRUE))
    }
    # Otherwise substitute told us nothing.  It does not substitute bindings
    # from .GlobalEnv -- which is the only environment this inspector reads --
    # so it returned the bare symbol, and using that as the answer reported
    # EVERY ordinary variable as an opaque `symbol` with no type, length or
    # preview.  The inspector was, in effect, a list of names.
    #
    # get0() reads the binding for real.  The cost, stated plainly: a
    # `delayedAssign` binding that substitute did not expose is forced here,
    # which runs user code during inspection.  Only the binding being
    # inspected, and only on builds where the probe above cannot tell -- but
    # it is a real side effect and it is the reason the old code chose the
    # safe, useless answer.
    #
    # And it is wrapped, because forcing is not merely a side effect: a promise
    # whose body raises turns one variable's read into a failure of the WHOLE
    # inspection, which is how this change first showed up -- the entire
    # variable list came back "failed closed" because one `delayedAssign` in
    # the session called stop(). A binding that cannot be read safely degrades
    # to the same opaque answer an unforced promise gets.
    tryCatch(
      list(active = FALSE, value = get0(name, envir = env, inherits = FALSE),
           lazy = FALSE),
      error = function(e) list(active = FALSE, value = NULL, lazy = TRUE),
      condition = function(e) list(active = FALSE, value = NULL, lazy = TRUE)
    )
  }

  inspect_one <- function(name) {
    binding <- binding_value(name)
    if (isTRUE(binding$active)) return(list(name = name, type = "active_binding"))
    if (isTRUE(binding$lazy)) {
      # An unforced promise stays opaque on purpose: reporting its body would
      # be reporting code the user has not run.
      return(list(name = name, type = "language"))
    }
    value <- binding$value
    kind <- typeof(value)
    entry <- list(name = name, type = kind)
    if (is.object(value)) return(entry)

    if (kind %in% c("logical", "integer", "double", "character", "raw")) {
      n <- length(value)
      entry$kind <- if (identical(kind, "character")) "text" else if (identical(kind, "raw")) "bytes" else "vector"
      entry$length <- n
      take <- min(n, sample_items)
      values <- if (take > 0L) lapply(seq_len(take), function(i) value[[i]]) else list()
      tokens <- lapply(values, scalar_token)
      if (all(vapply(tokens, function(x) !is.null(x), logical(1)))) {
        previews <- vapply(values, scalar_preview, character(1))
        entry$preview <- paste0("[", paste(previews, collapse = ", "), if (n > take) ", …" else "", "]")
        entry$fingerprint <- fingerprint(paste0(kind, ":", n, ":", paste(unlist(tokens), collapse = "|")))
      }
      return(entry)
    }

    if (identical(kind, "list")) {
      n <- length(value)
      entry$kind <- "container"; entry$length <- n
      take <- min(n, sample_items)
      values <- if (take > 0L) lapply(seq_len(take), function(i) value[[i]]) else list()
      tokens <- lapply(values, scalar_token)
      if (all(vapply(tokens, function(x) !is.null(x), logical(1)))) {
        previews <- vapply(values, scalar_preview, character(1))
        entry$preview <- paste0("[", paste(previews, collapse = ", "), if (n > take) ", …" else "", "]")
        entry$fingerprint <- fingerprint(paste0("list:", n, ":", paste(unlist(tokens), collapse = "|")))
      }
    }
    entry
  }

  entry_json <- function(entry) {
    fields <- c(paste0('"name":', esc(entry$name)), paste0('"type":', esc(entry$type)))
    if (!is.null(entry$kind)) fields <- c(fields, paste0('"kind":', esc(entry$kind)))
    if (!is.null(entry$length)) fields <- c(fields, paste0('"length":', sprintf("%.0f", entry$length)))
    if (!is.null(entry$preview)) fields <- c(fields, paste0('"preview":', esc(entry$preview)))
    if (!is.null(entry$fingerprint)) fields <- c(fields, paste0('"fingerprint":', esc(entry$fingerprint)))
    paste0("{", paste(fields, collapse = ","), "}")
  }

  inspect <- function(limit) {
    # No filter: this worker keeps nothing of its own in .GlobalEnv any more,
    # so every binding there is the user's. The old filter hid `.oai4s_*` and
    # quit/q -- and with them any user variable called `q` -- while the read
    # loop's `line` and `outcome`, which it did not know about, showed through.
    names <- ls(envir = globalenv(), all.names = TRUE, sorted = TRUE)
    selected <- names[seq_len(min(length(names), limit))]
    list(
      variables = lapply(selected, inspect_one),
      truncated = length(names) > length(selected),
      limit = limit
    )
  }

  respond <- function(id, result = NULL, error = NULL) {
    variables <- if (is.null(result)) list() else result$variables
    entries <- vapply(variables, entry_json, character(1))
    json <- paste0(
      '{"type":"variables_response","id":', esc(id),
      ',"variables":[', paste(entries, collapse = ","), "]",
      ',"truncated":', if (!is.null(result) && isTRUE(result$truncated)) "true" else "false",
      ',"limit":', if (is.null(result)) "0" else sprintf("%d", as.integer(result$limit)),
      ',"error":', if (is.null(error)) "null" else esc(error), "}"
    )
    write_frame(json)
  }
}, .oai4s_inspector)
lockEnvironment(.oai4s_inspector, bindings = TRUE)
lockBinding(".oai4s_inspector", .oai4s_private)

# --- protocol channels + main loop -------------------------------------------

.oai4s_out <- tryCatch(file("/dev/fd/3", open = "wt"), error = function(e) NULL)
if (is.null(.oai4s_out)) {
  message("openai4s r_worker: protocol fd 3 unavailable — spawn via kernel/r_kernel.py")
  quit(save = "no", status = 2)
}
.oai4s_in <- tryCatch(file("/dev/fd/4", open = "rt", blocking = TRUE),
                      error = function(e) NULL)
if (is.null(.oai4s_in)) {
  message("openai4s r_worker: protocol fd 4 unavailable — spawn via kernel/r_kernel.py")
  quit(save = "no", status = 2)
}

# Trace only after the private protocol connections exist.  R treats /dev/fd
# specially; wrapping base::file before those two handles are established can
# change how it classifies a pipe on some releases.
.oai4s_lineage$install()

.oai4s_have_jsonlite <- requireNamespace("jsonlite", quietly = TRUE)

.oai4s_regex_id <- function(line) {
  m <- regmatches(line, regexec('"id"[[:space:]]*:[[:space:]]*"([^"]*)"', line))[[1]]
  if (length(m) == 2L) m[2] else "unknown"
}

# Print warnings as they happen so they land in the cell's message sink instead
# of accumulating for a top-level that never returns; shadow quit()/q() so an R
# cell cannot silently kill the worker (worker.py traps SystemExit the same way).
# The shadows live in an attached environment ahead of package:base rather than
# in .GlobalEnv: a cell still resolves `quit` to the guard, but `rm(list=ls())`
# no longer removes it (after which quit() really exited the worker), and a user
# variable called `q` is no longer hidden from the Variable Inspector.
options(warn = 1)
.oai4s_guards <- attach(NULL, pos = 2L, name = "openai4s:guards",
                        warn.conflicts = FALSE)
assign("quit", function(...) stop("quit() is disabled inside openai4s R cells; the kernel stays alive"),
       envir = .oai4s_guards)
assign("q", function(...) stop("q() is disabled inside openai4s R cells; the kernel stays alive"),
       envir = .oai4s_guards)
lockEnvironment(.oai4s_guards, bindings = TRUE)

# Plots a cell draws on the default device become PNG files in the working
# directory -- Rplot_<cell>_<page>.png -- closed when the cell ends, so the
# Notebook shows them inline as it does a matplotlib figure. Rscript's default
# device wrote every plot of the session into one Rplots.pdf, which the
# Notebook could only offer as a link. Devices a cell opens itself (pdf(),
# png(...)) are untouched. Only where this R build can write PNG at all.
.oai4s_plots <- new.env(parent = emptyenv())
.oai4s_plots$cell <- 0L
.oai4s_plots$devices <- integer(0)
if (isTRUE(tryCatch(capabilities("png"), error = function(e) FALSE))) {
  options(device = function(...) {
    grDevices::png(filename = sprintf("Rplot_%d_%%02d.png", .oai4s_plots$cell),
                   width = 900L, height = 650L, res = 110L)
    .oai4s_plots$devices <- c(.oai4s_plots$devices, grDevices::dev.cur())
    invisible(NULL)
  })
}
.oai4s_close_plots <- function() {
  for (d in rev(.oai4s_plots$devices)) {
    if (d %in% grDevices::dev.list()) {
      tryCatch(grDevices::dev.off(which = d), error = function(e) NULL)
    }
  }
  .oai4s_plots$devices <- integer(0)
}

# parse one line and dispatch it; returns "shutdown" | "ok"
.oai4s_handle_line <- function(line) {
  frame <- NULL
  if (.oai4s_have_jsonlite) {
    frame <- tryCatch(jsonlite::fromJSON(line, simplifyVector = TRUE),
                      error = function(e) NULL)
  }
  if (is.null(frame) || !is.list(frame)) {
    if (grepl('"type"[[:space:]]*:[[:space:]]*"shutdown"', line)) return("shutdown")
    .oai4s_respond(
      .oai4s_regex_id(line), "", "",
      if (.oai4s_have_jsonlite) "invalid JSON request" else
        "openai4s R worker requires the 'jsonlite' package — install.packages(\"jsonlite\"), or choose an R that has it under Runtime environment (Python / R) in the session options",
      FALSE, NULL, NULL, 0, 0, 0L
    )
    return("ok")
  }
  type <- as.character(.oai4s_or(frame$type, "execute"))
  if (identical(type, "shutdown")) return("shutdown")
  if (identical(type, "inspect_variables")) {
    id <- as.character(.oai4s_or(frame$id, "unknown"))
    limit <- frame$limit
    valid_limit <- is.numeric(limit) && length(limit) == 1L && is.finite(limit) &&
      limit == floor(limit) && limit >= 1 && limit <= 500
    if (!isTRUE(valid_limit)) {
      .oai4s_inspector$respond(id, error = "invalid variable inspection limit")
      .oai4s_responded <<- TRUE
      return("ok")
    }
    inspected <- tryCatch(
      .oai4s_allow_interrupts(.oai4s_inspector$inspect(as.integer(limit))),
      error = function(e) NULL,
      interrupt = function(e) NULL
    )
    if (is.null(inspected)) {
      .oai4s_inspector$respond(id, error = "variable inspection failed closed")
    } else {
      .oai4s_inspector$respond(id, result = inspected)
    }
    .oai4s_responded <<- TRUE
    return("ok")
  }
  if (identical(type, "execute")) {
    id <- as.character(.oai4s_or(frame$id, "unknown"))
    sink_out <- .oai4s_or(frame$sink_out, NULL)
    sink_msg <- .oai4s_or(frame$sink_err, NULL)
    if (is.null(sink_out) || is.null(sink_msg) ||
        !nzchar(sink_out) || !nzchar(sink_msg)) {
      # Refused rather than run uncaptured. The host is this worker's only
      # caller and always supplies both fifos; running the cell anyway would
      # execute it for real and then report no output at all, which reads as
      # "the code printed nothing" rather than as the protocol break it is.
      .oai4s_respond(
        id, "", "",
        "R kernel received an execute frame with no host capture sinks",
        FALSE, NULL, NULL, 0, 0, NULL
      )
      return("ok")
    }
    .oai4s_run(
      as.character(.oai4s_or(frame$code, "")),
      id,
      as.character(sink_out),
      as.character(sink_msg)
    )
  }
  # host_response frames only follow a host_call, which this worker never
  # emits — a stray one is stale desync; ignore (worker.py parity).
  "ok"
}

# A function, so `line` and `outcome` are locals of its frame rather than
# bindings anyone can list; the connection and the one-response flag it
# reassigns are the private environment's, hence `<<-`.
.oai4s_main <- function() {
repeat {
  line <- tryCatch(
    readLines(.oai4s_in, n = 1L, warn = FALSE),
    interrupt = function(e) "",       # only an R older than 3.5.0 gets here
    error = function(e) NULL
  )
  if (is.null(line)) {
    # read failed (user closeAllConnections()): the raw process fd 4 is still
    # open — reopen once; a second failure means the host is really gone
    .oai4s_in <<- tryCatch(file("/dev/fd/4", open = "rt", blocking = TRUE),
                           error = function(e) NULL)
    if (is.null(.oai4s_in)) break
    line <- tryCatch(readLines(.oai4s_in, n = 1L, warn = FALSE),
                     interrupt = function(e) "",
                     error = function(e) character(0))
  }
  if (length(line) == 0L) break       # EOF — the host closed the pipe
  if (!nzchar(line)) next

  # A signal that is waiting here came while no cell ran, so it is dropped.
  # Sys.sleep() checks for one even when it does not sleep. The same check can
  # raise an error, if a time limit that a cell has set is over by now.
  tryCatch(.oai4s_allow_interrupts(base::Sys.sleep(0)),
           interrupt = function(e) NULL, error = function(e) NULL)

  # In non-interactive Rscript ANY uncaught condition halts the interpreter —
  # including internal errors in parse/respond and, on an R older than 3.5.0, a
  # latched SIGINT. One frame may fail; the worker itself must survive it, and
  # each execute frame gets exactly ONE response (.oai4s_responded guards the
  # fallback).
  .oai4s_responded <<- FALSE
  outcome <- tryCatch(
    .oai4s_handle_line(line),
    interrupt = function(e) "interrupted",
    error = function(e) paste0("internal error: ", conditionMessage(e))
  )
  if (identical(outcome, "shutdown")) break
  if (!identical(outcome, "ok")) {
    # The fallback runs at the loop's top level, where nothing else would
    # catch a condition: when its own helpers raised, Rscript halted -- which
    # is how a cell that had deleted them turned one failed frame into a dead
    # kernel. Guarded here so the fallback can fail without taking the worker
    # with it.
    tryCatch(.oai4s_unwind_sinks(),
             error = function(e) NULL, interrupt = function(e) NULL)
    if (!.oai4s_responded) {
      # rss is NULL, not 0L, for the reason .oai4s_rss_kb() gives at the top of
      # this file: 0 is a measurement this worker cannot make. It matters more
      # here than anywhere else, because sink_capture = TRUE merges genuinely
      # measured byte counters into the same usage dict -- a fabricated zero
      # sitting beside real numbers reads as measured, and reaches
      # execution_log.peak_rss_kb as one. The refusal at the top of
      # .oai4s_handle_line already passes NULL; these now agree with it.
      reported <- tryCatch({
        if (identical(outcome, "interrupted")) {
          .oai4s_respond(.oai4s_regex_id(line), "", "", "Interrupted", TRUE,
                         NULL, NULL, 0, 0, NULL, sink_capture = TRUE)
        } else {
          .oai4s_respond(.oai4s_regex_id(line), "", "",
                         paste0("openai4s r_worker ", outcome), FALSE,
                         NULL, NULL, 0, 0, NULL, sink_capture = TRUE)
        }
        TRUE
      }, error = function(e) FALSE, interrupt = function(e) FALSE)
      # A frame nobody answers leaves the manager waiting on an id that never
      # arrives, which reads as a hang. If even the fallback could not write
      # one, exit instead: the host then sees a dead worker, which it reports.
      if (!isTRUE(reported) && !.oai4s_responded) break
    }
  }
}
}

.oai4s_suspend_interrupts(.oai4s_main())
}, envir = new.env(parent = globalenv()))
