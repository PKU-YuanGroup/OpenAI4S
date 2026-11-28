"""Manual Notebook Cell submission receipts, as the kernel routes use them.

`POST /frames/{fid}/kernel/execute` with a ``client_request_id`` claims a
receipt before it takes a ticket, correlates the ticket before the worker
thread starts, and records the outcome; `GET /frames/{fid}/kernel/admissions/
{client_request_id}` reads it. A browser whose 202 was lost asks the GET
instead of running the Cell a second time.

The plain-message receipt operations sit on `SessionRunner` itself
(`claim_message_receipt` .. `message_receipt`), because they were written
there first. These are the same five operations for manual Cells, kept out of
the gateway facade: the runner owns one instance (``runner.repl_receipts``)
and calls nothing on it but the Cell link -- bound to the receipt's own
ticket when it is queued -- and the admission-time branch check. The
store-side rules -- states, compare-and-set transitions, how a ``pending``
row is read -- are the ones in :mod:`openai4s.storage.repl_admissions`.
"""

from __future__ import annotations

import threading
import traceback
import weakref
from typing import Any

from openai4s.server.errors import GatewayError, error_code_for
from openai4s.server.execution_coordinator import ExecutionCancelled
from openai4s.storage import repl_admissions as receipts

#: Why a receipted Cell was not run on the branch it was submitted for: the
#: queue-time refusal's code and the admission-time cancellation's reason.
BRANCH_CHANGED = "branch_changed"
BRANCH_CHANGED_MESSAGE = (
    "the session switched to another branch before this cell was queued; "
    "it was not run"
)

#: The owner kind every manual Cell's ticket carries.
OWNER_KIND = "user_repl"

Key = tuple[str, str, str]


class ReplReceipts:
    """Claim, correlate, accept, refuse and read manual Cell receipts.

    Reads the runner's Store and daemon instance at call time rather than
    capturing them: a restart is simulated in tests by replacing the
    instance id and :attr:`local`, and both must be seen by the next read.
    """

    def __init__(self, runner: Any) -> None:
        self._runner = runner
        #: This daemon's own record of the receipts it is claiming, and of
        #: any outcome whose durable write failed. Per process on purpose.
        self.local = receipts.LocalOutcomes()
        #: The job each receipted ticket was correlated to, keyed by the
        #: ticket object itself: the only ticket whose Cell may write that
        #: receipt's Cell link. A legacy request that reuses a receipted
        #: execution id holds another ticket, and a previous daemon's tickets
        #: are not here at all. Weak, so an entry never outlives its ticket.
        self._ticket_jobs: weakref.WeakKeyDictionary[Any, str] = (
            weakref.WeakKeyDictionary()
        )
        self._ticket_jobs_lock = threading.Lock()

    @property
    def _repository(self) -> receipts.ReplAdmissionRepository:
        return self._runner.store.repl_admissions

    def _instance(self) -> str:
        return str(self._runner._owner_instance_id)

    def claim(
        self,
        root_frame_id: str,
        initiator: str,
        client_request_id: str,
        *,
        digest: str,
        language: str,
        branch_id: str,
    ) -> tuple[bool, dict]:
        """Claim the key, or return the row another request already holds."""
        created, row = self._repository.claim(
            root_frame_id=root_frame_id,
            initiator=initiator,
            client_request_id=client_request_id,
            request_digest=digest,
            language=language,
            branch_id=branch_id,
            daemon_instance=self._instance(),
        )
        if created:
            self.local.begin((root_frame_id, initiator, client_request_id))
        return created, row

    def correlate(self, key: Key, job: Any) -> None:
        """Durable before the worker starts, or the start is aborted.

        Runs as `submit_repl`'s ``on_admitted``, inside the guard around
        `Thread.start`. Any failure -- a raise, a commit whose outcome is
        unknown, a CAS that matched nothing -- is the same answer: the
        receipt cannot name this ticket, so the Cell must not run.
        """
        root_frame_id, initiator, client_request_id = key
        try:
            recorded = self._repository.correlate(
                root_frame_id=root_frame_id,
                initiator=initiator,
                client_request_id=client_request_id,
                job_id=job.job_id,
                execution_id=job.execution_id,
            )
        except Exception as error:  # noqa: BLE001
            raise GatewayError(
                500,
                "the submission receipt could not be recorded; the cell was "
                "not started",
                "admission_not_recorded",
            ) from error
        if not recorded:
            raise GatewayError(
                500,
                "the submission receipt could not be recorded; the cell was "
                "not started",
                "admission_not_recorded",
            )

    def accept(self, key: Key, job: Any) -> None:
        """The worker started. Never raises: the Cell is already running.

        A failed write leaves the row ``pending``; this daemon's own record
        then says what happened, and a later daemon reads the row from the
        Cell link if the Cell got that far, else as ``indeterminate``.
        """
        root_frame_id, initiator, client_request_id = key
        try:
            if self._repository.accept(
                root_frame_id=root_frame_id,
                initiator=initiator,
                client_request_id=client_request_id,
                job_id=job.job_id,
            ):
                self.local.settle(key)
                return
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        self.local.record(key, receipts.LocalOutcomes.STARTED, job_id=job.job_id)

    def refuse(self, key: Key, error: BaseException, *, correlated: bool) -> None:
        """The Cell was not started. Never raises: the refusal propagates."""
        if isinstance(error, GatewayError):
            code = error.error_code or error_code_for(error.code)
            status: int | None = int(error.code)
        else:
            # Correlated means the ticket existed and only the worker thread
            # failed to start; uncorrelated means something failed earlier.
            code = "worker_not_started" if correlated else "internal_error"
            status = 500
        root_frame_id, initiator, client_request_id = key
        try:
            if self._repository.refuse(
                root_frame_id=root_frame_id,
                initiator=initiator,
                client_request_id=client_request_id,
                code=code,
                status=status,
            ):
                self.local.settle(key)
                return
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        self.local.record(
            key, receipts.LocalOutcomes.NOT_STARTED, code=code, status=status
        )

    def receipt(
        self,
        root_frame_id: str,
        initiator: str,
        client_request_id: str,
        *,
        row: dict | None = None,
    ) -> dict | None:
        """The receipt as a client is told it, ``pending`` resolved. Read-only.

        None when this identity has no such receipt in this session -- the
        same answer for a stranger's key and a guessed one.
        """
        if row is None:
            row = self._repository.get(
                root_frame_id=root_frame_id,
                initiator=initiator,
                client_request_id=client_request_id,
            )
        if row is None:
            return None
        key = (root_frame_id, initiator, client_request_id)
        local = self.local.get(key)
        state, code = receipts.repl_effective_state(
            row, current_instance=self._instance(), local=local
        )
        refused = state == receipts.REFUSED
        execution_id = None if refused else row.get("execution_id")
        refusal_status = row.get("refusal_status")
        if refused and local is not None and local.get("status") is not None:
            refusal_status = local.get("status")
        return {
            "client_request_id": client_request_id,
            "frame_id": root_frame_id,
            "admission_state": state,
            # What was asked, frozen at the claim: a switch since does not
            # change which branch this Cell was submitted for.
            "language": row.get("language"),
            "branch_id": row.get("branch_id"),
            "job_id": None if refused else row.get("job_id"),
            "execution_id": execution_id,
            "owner": (
                {"kind": OWNER_KIND, "id": execution_id} if execution_id else None
            ),
            # Set once the Cell's attempt existed: where the execution log
            # has it after it left the queue.
            "producing_cell_id": None if refused else row.get("producing_cell_id"),
            "refusal": (
                {"code": code or "refused", "status": refusal_status}
                if refused
                else None
            ),
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
        }

    def bind_ticket(self, ticket: Any, job: Any) -> None:
        """This ticket's Cell, and only it, may link the receipt ``job`` names.

        Called by `submit_repl` once the receipt's correlation to ``job`` is
        durable and before the worker starts, the one place that holds both.
        """
        with self._ticket_jobs_lock:
            self._ticket_jobs[ticket] = str(job.job_id)

    def link_cell(
        self, root_frame_id: str, ticket: Any, producing_cell_id: str
    ) -> None:
        """Record the Cell a receipted execution produced. Never raises.

        ``ticket`` is the one the Cell runs under; a ticket no receipt was
        bound to (`bind_ticket`) links nothing, whatever execution id it
        names. Best-effort by design: the Cell is already running, and losing
        the link costs a restarted daemon its exact evidence (the row reads
        ``indeterminate`` there) rather than costing the user their Cell.
        """
        try:
            with self._ticket_jobs_lock:
                job_id = self._ticket_jobs.get(ticket)
            if job_id is None:
                return
            self._repository.link_cell(
                root_frame_id=root_frame_id,
                execution_id=ticket.execution_id,
                job_id=job_id,
                daemon_instance=self._instance(),
                producing_cell_id=producing_cell_id,
            )
        except Exception:  # noqa: BLE001 - never fail a running Cell
            traceback.print_exc()

    def require_admitted_branch(
        self, root_frame_id: str, project_id: str, ticket: Any
    ) -> None:
        """Cancel a receipted Cell whose session moved branch while it waited.

        The queue refuses a Cell whose branch changed before it was queued,
        but an activation queued *ahead* of it swaps the session's runtime
        while the Cell waits, and the Cell would then run on the new branch
        under a ticket and a receipt that both name the old one -- provenance
        that is wrong rather than absent. Called once the ticket is admitted,
        when nothing else can move the branch until the Cell finishes.
        """
        live = self._runner._state(root_frame_id, project_id).branch_id
        if live == ticket.branch_id:
            return
        self._runner.executions.cancel(
            root_frame_id,
            execution_id=ticket.execution_id,
            owner=ticket.owner,
            reason=BRANCH_CHANGED,
        )
        raise ExecutionCancelled(BRANCH_CHANGED)


__all__ = [
    "BRANCH_CHANGED",
    "BRANCH_CHANGED_MESSAGE",
    "OWNER_KIND",
    "ReplReceipts",
]
