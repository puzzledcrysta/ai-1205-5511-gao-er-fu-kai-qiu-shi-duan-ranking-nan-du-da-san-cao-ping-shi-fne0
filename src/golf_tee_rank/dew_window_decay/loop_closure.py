from __future__ import annotations

from golf_tee_rank.dew_window_decay.contracts import (
    LoopClosure,
    LoopTopology,
    MaintenanceWindow,
)


class LoopClosureResolver:
    """Adjudicates blackout scope from loop completeness instead of blanket course closure.

    A maintenance window names the fairways/holes taken out of play. A sellable 18-hole
    loop must remain fully playable, so every loop traversing a closed fairway is closed
    for the window; untouched loops (e.g. the south nine while the north eighteen is swept)
    stay on sale. Windows without scope retain the legacy whole-course semantics.
    """

    @staticmethod
    def resolve(
        windows: list[MaintenanceWindow],
        topology: LoopTopology,
    ) -> list[LoopClosure]:
        closures: list[LoopClosure] = []
        for win in windows:
            if win.is_course_wide:
                closures.append(
                    LoopClosure(
                        label=win.label,
                        start_ts=win.start_ts,
                        end_ts=win.end_ts,
                        closed_fairways=frozenset(),
                        affected_loops=frozenset(topology.loop_fairways.keys()),
                        course_wide=True,
                        basis_note="unscoped window: whole course blackout, every loop closed",
                    )
                )
                continue

            derived = topology.loops_touching_fairways(win.closed_fairways)
            affected = frozenset(win.course_loops | derived)
            unknown_loops = sorted(loop for loop in win.course_loops if loop not in topology.loop_fairways)
            note_parts: list[str] = []
            if derived:
                note_parts.append(
                    "loops traversing closed fairways cannot complete a full round: " + ",".join(sorted(derived))
                )
            if win.course_loops:
                explicit = sorted(win.course_loops)
                note_parts.append("explicitly closed loops: " + ",".join(explicit))
            if unknown_loops:
                note_parts.append("loops absent from topology honored explicitly: " + ",".join(unknown_loops))
            if not affected:
                note_parts.append("no known loop traverses the named fairways; no loop closure derived")
            closures.append(
                LoopClosure(
                    label=win.label,
                    start_ts=win.start_ts,
                    end_ts=win.end_ts,
                    closed_fairways=frozenset(win.closed_fairways),
                    affected_loops=affected,
                    course_wide=False,
                    derived_loops=derived,
                    basis_note="; ".join(note_parts),
                )
            )
        return closures

    @staticmethod
    def find_blocking_closure(
        closures: list[LoopClosure],
        tee_ts: int,
        course_loop: str,
    ) -> LoopClosure | None:
        for closure in closures:
            if closure.blocks(tee_ts, course_loop):
                return closure
        return None
