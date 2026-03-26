"""CLI for Skill Anything — record, synthesize, play, list, show, delete."""

from __future__ import annotations

import json
import logging
import signal
import sys
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

from skill_anything.core.types import RecordingSession

console = Console()


def _load_dotenv() -> None:
    """Load ``.env`` from cwd, then from the project root (editable install) without overriding os.environ."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return

    load_dotenv()
    root_env = Path(__file__).resolve().parent.parent / ".env"
    if root_env.is_file():
        load_dotenv(root_env, override=False)


_load_dotenv()


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


@click.group()
@click.option("-v", "--verbose", is_flag=True, help="Enable debug logging")
def cli(verbose: bool) -> None:
    """Skill Anything — Record, synthesize, and replay macOS automation skills."""
    _setup_logging(verbose)


@cli.command()
@click.option("--name", "-n", prompt="Skill name", help="Name for this skill")
@click.option("--timeout", "-t", default=300, help="Max recording time in seconds")
@click.option("--description", "-d", default="", help="What task are you recording?")
@click.option("--no-screenshots", is_flag=True, help="Disable screenshot capture")
@click.option("--no-synthesize", is_flag=True, help="Save raw recording without LLM synthesis")
def record(name: str, timeout: int, description: str, no_screenshots: bool, no_synthesize: bool) -> None:
    """Record a user demonstration and synthesize into a skill."""
    _record_and_synthesize(
        name=name,
        timeout=timeout,
        description=description,
        no_screenshots=no_screenshots,
        no_synthesize=no_synthesize,
    )


@cli.command()
@click.argument("task")
@click.option("--timeout", "-t", default=300, help="Max recording time in seconds")
@click.option("--no-screenshots", is_flag=True, help="Disable screenshot capture")
def demo(task: str, timeout: int, no_screenshots: bool) -> None:
    """Demonstrate a task with natural language description.

    Example: skill demo "去arxiv下载名为CoVe的paper"

    Claude will automatically infer the skill name (e.g. download-paper)
    and parameters (e.g. paper_name=CoVe, site=arxiv) from your description
    and your recorded actions.
    """
    console.print(f"[bold green]Task:[/] {task}")
    console.print("[dim]Claude will auto-generate the skill name and parameters from your description.[/]")
    _record_and_synthesize(
        name="",  # Claude will generate the name
        timeout=timeout,
        description=task,
        no_screenshots=no_screenshots,
        no_synthesize=False,
    )


def _record_and_synthesize(
    name: str,
    timeout: int,
    description: str,
    no_screenshots: bool,
    no_synthesize: bool,
) -> None:
    """Shared logic for record and demo commands."""
    from skill_anything.core.recorder import Recorder
    from skill_anything.store.skill_store import SkillStore

    if name:
        console.print(f"[bold green]Recording skill:[/] {name}")
    console.print("Perform your task now. Press [bold]Esc[/] or [bold]Ctrl+C[/] to stop.\n")

    recorder = Recorder(
        timeout=timeout,
        capture_screenshots=not no_screenshots,
        task_description=description,
    )

    # Handle Ctrl+C gracefully
    def _sigint_handler(sig, frame):
        console.print("\n[yellow]Stopping recording...[/]")
        recorder.stop()

    signal.signal(signal.SIGINT, _sigint_handler)

    recorder.start()
    session = recorder.wait()

    if not session.actions:
        console.print("[red]No actions recorded.[/]")
        return

    console.print(f"\n[green]Recorded {len(session.actions)} actions.[/]")

    store = SkillStore()

    if no_synthesize:
        # Save raw recording — strip screenshots to keep file small
        fallback_name = name or "untitled"
        session_copy = session.model_copy(deep=True)
        for action in session_copy.actions:
            action.screenshot_b64 = ""
        session_path = store.store_dir / f"{fallback_name}.session.json"
        session_path.write_text(session_copy.model_dump_json(indent=2))
        console.print(f"Raw recording saved to: {session_path}")
        return

    # Synthesize with LLM
    console.print("[cyan]Synthesizing skill with Claude...[/]")
    try:
        from skill_anything.synthesizer.skill_generator import synthesize_skill

        skill = synthesize_skill(session, name=name, task_description=description)
        path = store.save(skill)
        console.print(f"[bold green]Skill saved:[/] {path}")
        console.print(f"  Name: [cyan]{skill.name}[/]")
        console.print(f"  Description: {skill.description}")
        console.print(f"  Steps: {len(skill.steps)}")
        if skill.params:
            console.print(f"  [bold]Parameters:[/]")
            for p in skill.params:
                default = f" (default: {p.default_value!r})" if p.default_value else ""
                console.print(f"    - {p.name}: {p.description}{default}")
    except Exception as e:
        console.print(f"[red]Synthesis failed:[/] {e}")
        # Save raw session as fallback — strip screenshots to keep file small
        fallback_name = name or "untitled"
        session_copy = session.model_copy(deep=True)
        for action in session_copy.actions:
            action.screenshot_b64 = ""
        session_path = store.store_dir / f"{fallback_name}.session.json"
        session_path.write_text(session_copy.model_dump_json(indent=2))
        console.print(f"Raw recording saved to: {session_path}")


@cli.command()
@click.argument("name")
@click.option("--param", "-p", multiple=True, help="Parameters as key=value")
def play(name: str, param: tuple[str, ...]) -> None:
    """Play a saved skill with optional parameters."""
    from skill_anything.core.player import Player
    from skill_anything.store.skill_store import SkillStore

    store = SkillStore()
    try:
        skill = store.load(name)
    except FileNotFoundError:
        console.print(f"[red]Skill {name!r} not found.[/]")
        sys.exit(1)

    # Parse params
    params = {}
    for p in param:
        if "=" not in p:
            console.print(f"[red]Invalid param format: {p!r} (expected key=value)[/]")
            sys.exit(1)
        k, v = p.split("=", 1)
        params[k] = v

    # Show what we're about to do
    console.print(f"[bold green]Playing skill:[/] {skill.name}")
    if skill.description:
        console.print(f"  {skill.description}")
    if params:
        console.print(f"  Params: {params}")
    console.print(f"  Steps: {len(skill.steps)}")
    console.print()

    player = Player(skill, params)
    try:
        player.play()
        console.print("[bold green]Done.[/]")
    except Exception as e:
        console.print(f"[red]Playback failed:[/] {e}")
        err = str(e).lower()
        if "fail-safe" in err or "failsafe" in err:
            console.print(
                "[yellow]Tip:[/] PyAutoGUI stops if the cursor hits the screen corner. "
                "Keep hands off the trackpad/mouse during play, or run with "
                "[bold]SKILL_ANYTHING_DISABLE_FAILSAFE=1 skill play …[/] (less safe)."
            )
        sys.exit(1)


@cli.command("list")
def list_skills() -> None:
    """List all saved skills."""
    from skill_anything.store.skill_store import SkillStore

    store = SkillStore()
    skills = store.list_skills()

    if not skills:
        console.print("[dim]No skills saved yet. Use 'skill record' to create one.[/]")
        return

    table = Table(title="Saved Skills")
    table.add_column("Name", style="green")
    table.add_column("App", style="cyan")
    table.add_column("Description")

    for s in skills:
        table.add_row(s["name"], s["app"], s["description"])

    console.print(table)


@cli.command()
@click.argument("name")
def show(name: str) -> None:
    """Show details of a saved skill."""
    from skill_anything.store.skill_store import SkillStore

    store = SkillStore()
    try:
        skill = store.load(name)
    except FileNotFoundError:
        console.print(f"[red]Skill {name!r} not found.[/]")
        sys.exit(1)

    console.print(f"[bold green]{skill.name}[/]")
    if skill.description:
        console.print(f"  {skill.description}")
    if skill.app:
        console.print(f"  App: [cyan]{skill.app}[/]")

    if skill.params:
        console.print("\n[bold]Parameters:[/]")
        for p in skill.params:
            default = f" (default: {p.default_value!r})" if p.default_value else ""
            console.print(f"  - {p.name}: {p.description}{default}")

    if skill.preconditions:
        console.print("\n[bold]Preconditions:[/]")
        for pre in skill.preconditions:
            console.print(f"  - {pre}")

    console.print(f"\n[bold]Steps ({len(skill.steps)}):[/]")
    for i, step in enumerate(skill.steps):
        label = step.note or f"{step.action} {step.target or step.position or ''}"
        console.print(f"  {i + 1}. {label}")


@cli.command()
@click.argument("name")
@click.confirmation_option(prompt="Are you sure you want to delete this skill?")
def delete(name: str) -> None:
    """Delete a saved skill."""
    from skill_anything.store.skill_store import SkillStore

    store = SkillStore()
    if store.delete(name):
        console.print(f"[green]Deleted skill {name!r}.[/]")
    else:
        console.print(f"[red]Skill {name!r} not found.[/]")


@cli.command()
@click.argument("session_file", type=click.Path(exists=True))
@click.option("--name", "-n", default="", help="Skill name")
@click.option("--description", "-d", default="", help="Task description")
def synthesize(session_file: str, name: str, description: str) -> None:
    """Synthesize a skill from a raw recording session file."""
    from skill_anything.store.skill_store import SkillStore
    from skill_anything.synthesizer.skill_generator import synthesize_skill

    with open(session_file) as f:
        data = json.load(f)

    session = RecordingSession.model_validate(data)

    console.print(f"[cyan]Synthesizing from {len(session.actions)} recorded actions...[/]")

    try:
        skill = synthesize_skill(session, name=name, task_description=description)
        store = SkillStore()
        path = store.save(skill)
        console.print(f"[bold green]Skill saved:[/] {path}")
        console.print(f"  Name: {skill.name}")
        console.print(f"  Steps: {len(skill.steps)}, Params: {len(skill.params)}")
    except Exception as e:
        console.print(f"[red]Synthesis failed:[/] {e}")
        sys.exit(1)


if __name__ == "__main__":
    cli()
