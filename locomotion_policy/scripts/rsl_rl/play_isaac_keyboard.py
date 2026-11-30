"""Isaac Lab interactive keyboard control and headless evaluation for the Go2 + standard PiPER locomotion policy."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import policy_contract as spec

from isaaclab.app import AppLauncher

DEFAULT_POLICY_PT = ROOT / "policies" / "go2_piper_hip095" / "policy.pt"

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--task", type=str, default="Go2-Piper-Standard-Flat-v0", choices=["Go2-Piper-Standard-Flat-v0", "Go2-Piper-Standard-Rough-v0"])
parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY_PT, help="Exported TorchScript policy.pt path")
parser.add_argument("--commands", type=float, nargs=5, default=[0.0, 0.0, 0.0, 0.0, 0.0], metavar=("VX", "VY", "WZ", "PITCH", "DH"))
parser.add_argument("--steps", type=int, default=None, help="Simulation steps (default: 500 headless / unlimited GUI)")
parser.add_argument("--arm-motion", action="store_true", help="Enable random arm motion (default holds HOME_ARM)")
parser.add_argument("--video", action="store_true", default=False, help="Record MP4 video")
parser.add_argument("--video_length", type=int, default=400, help="Video length in steps")
parser.add_argument("--real-time", action="store_true", default=False)
parser.add_argument("--report", type=Path, default=None)
AppLauncher.add_app_launcher_args(parser)
args_cli = parser.parse_args()
if args_cli.video:
    args_cli.enable_cameras = True

app_launcher = AppLauncher(args_cli)
simulation_app = app_launcher.app

import gymnasium as gym
import numpy as np
import torch

import isaaclab_tasks  # noqa: F401
import locomanipulation_teleop_isaaclab.tasks  # noqa: F401
from isaaclab_tasks.utils import parse_env_cfg


class IsaacKeyboardController:
    """Viewport keyboard listener (W/S vx, A/D vy, Q/E wz, I/K pitch, U/O dh, 0 zero-all)."""

    def __init__(self, initial: list[float]):
        self.target = np.array(initial, dtype=np.float32)
        self._sub = None
        self._input = None
        self._keyboard = None
        try:
            import carb.input
            import omni.appwindow

            app_window = omni.appwindow.get_default_app_window()
            if app_window is not None:
                self._keyboard = app_window.get_keyboard()
                self._input = carb.input.acquire_input_interface()
                self._key_enum = carb.input.KeyboardInput
                self._event_type = carb.input.KeyboardEventType
                self._bindings = {
                    self._key_enum.W: (0, 0.05),
                    self._key_enum.S: (0, -0.05),
                    self._key_enum.A: (1, 0.05),
                    self._key_enum.D: (1, -0.05),
                    self._key_enum.Q: (2, 0.10),
                    self._key_enum.E: (2, -0.10),
                    self._key_enum.I: (3, 0.05),
                    self._key_enum.K: (3, -0.05),
                    self._key_enum.U: (4, 0.01),
                    self._key_enum.O: (4, -0.01),
                }
                self._sub = self._input.subscribe_to_keyboard_events(self._keyboard, self._on_event)
                print("Isaac Keyboard: W/S vx, A/D vy, Q/E wz, I/K pitch, U/O dh, KEY_0 zero-all", flush=True)
        except Exception as exc:
            print(f"[INFO] Viewport keyboard unavailable ({exc}); using --commands target.", flush=True)

    def _on_event(self, event, *args, **kwargs):
        if event.type != self._event_type.KEY_PRESS:
            return True
        if event.input == self._key_enum.KEY_0:
            self.target.fill(0.0)
        elif event.input in self._bindings:
            axis, delta = self._bindings[event.input]
            self.target[axis] = float(
                np.clip(self.target[axis] + delta, spec.COMMAND_LOW[axis], spec.COMMAND_HIGH[axis])
            )
        else:
            return True
        vx, vy, wz, pitch, dh = self.target
        print(f"target vx={vx:+.2f} vy={vy:+.2f} wz={wz:+.2f} pitch={pitch:+.2f} dh={dh:+.2f}", flush=True)
        return True


def main():
    policy_path = args_cli.policy.resolve()
    manifest = policy_path.parent / "policy_contract.json"
    if manifest.is_file():
        spec.validate_manifest(manifest)

    env_cfg = parse_env_cfg(args_cli.task, device=args_cli.device, num_envs=1)
    env_cfg.noise = False
    env_cfg.observation_noise_model = None
    env_cfg.action_noise_model = None
    env_cfg.random_commands = False
    env_cfg.random_arm = False
    env_cfg.arm_motion = bool(args_cli.arm_motion)
    env_cfg.episode_length_s = 3600.0 if (not args_cli.headless and args_cli.steps is None) else 60.0

    env = gym.make(args_cli.task, cfg=env_cfg, render_mode="rgb_array" if args_cli.video else None)
    if args_cli.video:
        video_dir = ROOT / "reports" / "videos"
        video_dir.mkdir(parents=True, exist_ok=True)
        env = gym.wrappers.RecordVideo(
            env,
            video_folder=str(video_dir),
            step_trigger=lambda step: step == 0,
            video_length=args_cli.video_length,
            disable_logger=True,
        )

    device = env.unwrapped.device
    policy = torch.jit.load(str(policy_path), map_location=device)
    policy.eval()

    kbd = IsaacKeyboardController(args_cli.commands) if not args_cli.headless else None
    fixed_cmd = np.array(args_cli.commands, dtype=np.float32)
    max_steps = args_cli.steps if args_cli.steps is not None else (args_cli.video_length if args_cli.video else (500 if args_cli.headless else 10**9))

    obs_dict, _ = env.reset()
    obs = obs_dict["policy"]
    dt = env.unwrapped.step_dt
    samples = {}
    terminations = 0
    step = 0

    while simulation_app.is_running() and step < max_steps:
        t0 = time.monotonic()
        cmd_np = kbd.target if kbd is not None else fixed_cmd
        cmd_t = torch.tensor(cmd_np, dtype=torch.float32, device=device).unsqueeze(0)
        env.unwrapped.set_commands(cmd_t)
        with torch.inference_mode():
            actions = policy(obs)
        obs_dict, _, terminated, truncated, _ = env.step(actions)
        obs = obs_dict["policy"]
        terminations += int(terminated.sum().item())
        if step > 100:
            for k, v in env.unwrapped.metrics().items():
                if v.dtype != torch.bool:
                    samples.setdefault(k, []).append(float(v.square().mean().item()))
        step += 1
        if args_cli.real_time or not args_cli.headless:
            sleep_t = dt - (time.monotonic() - t0)
            if sleep_t > 0:
                time.sleep(sleep_t)

    report = dict(
        policy=str(policy_path),
        task=args_cli.task,
        hold_arm=not args_cli.arm_motion,
        commands=args_cli.commands,
        steps=step,
        terminations=terminations,
        rmse={k: (sum(v) / len(v)) ** 0.5 for k, v in samples.items()},
    )
    if args_cli.report is not None:
        args_cli.report.parent.mkdir(parents=True, exist_ok=True)
        args_cli.report.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    env.close()


if __name__ == "__main__":
    main()
    simulation_app.close()
