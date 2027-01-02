"""Trusted local bindings for the existing verified candidate recovery pipeline."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Callable

from openai4s.kernel.recovery import (
    REPLAY_SAFE,
    BootstrapManifest,
    KernelRecoveryOrchestrator,
    RecoveryRecipe,
    RecoveryStep,
    replay_safety_error,
)

from .continuation import BoundaryRestoreError, RestoreReport
from .models import Episode


@dataclass(frozen=True)
class KernelReplay:
    """Bound to one engine. The local runtime, not checkpoint JSON, grants replay.

    The orchestrator must build a fresh candidate and publish it into this
    engine only. The capture callback must include the complete required history.
    """

    manifest: BootstrapManifest
    capture_recipe: Callable[[], RecoveryRecipe]
    approve_recipe: Callable[[RecoveryRecipe], bool]
    orchestrator: KernelRecoveryOrchestrator

    def _identity(self, workspace: Path) -> str:
        if Path(self.manifest.working_directory).resolve() != workspace.resolve():
            raise ValueError("kernel must be bound to the episode workspace")
        # Only the working directory is relocated. Never run a bootstrap hook,
        # interpreter or sidecar supplied by a serialized checkpoint.
        return replace(self.manifest, working_directory=".").manifest_id

    def capture(self, workspace: Path) -> dict[str, Any]:
        return {
            "manifest_id": self._identity(workspace),
            "recipe": asdict(self.capture_recipe()),
        }

    def restore(
        self,
        saved: dict[str, Any],
        workspace: Path,
        episode: Episode,
        report: RestoreReport,
    ) -> None:
        report.kernel_restored = False
        value = saved["recipe"]
        recipe = RecoveryRecipe(
            **{
                **value,
                "steps": tuple(RecoveryStep(**s) for s in value["steps"]),
                "required_symbols": {
                    k: tuple(names) for k, names in value["required_symbols"].items()
                },
            }
        )
        language = self.manifest.language
        # Preflight the entire recipe before starting even the first Cell.
        # Workspace hydration has already happened in the child; this path
        # never dispatches arbitrary Host or Artifact operations.
        if (
            saved["manifest_id"] != self._identity(workspace)
            or recipe.namespace_coverage == "unverified"
            or (bool(recipe.steps) and recipe.namespace_coverage != "verified")
            or any(
                step.kind != "replay_cell"
                or step.replay_policy != REPLAY_SAFE
                or step.payload.get("language", language) != language
                or replay_safety_error(
                    step.payload.get("code", ""),
                    language=language,
                    declared_host_methods=step.payload.get("host_methods", ()),
                )
                is not None
                for step in recipe.steps
            )
            or self.approve_recipe(recipe) is not True
        ):
            report.status = "partial"
            raise BoundaryRestoreError(
                report, "kernel recipe not approved for safe replay"
            )
        result = self.orchestrator.restore(
            root_frame_id=episode.session_id,
            branch_id=episode.episode_id,
            manifest=self.manifest,
            recipe=recipe,
            source_generation_id=None,
        )
        if result.status != "active" or result.issues:
            report.status = "partial" if result.status == "partial" else "failed"
            raise BoundaryRestoreError(report, f"kernel recovery: {result.status}")
        report.kernel_restored = True
