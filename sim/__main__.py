
import sys


def main():

    if len(sys.argv) < 2:

        print("INSPECTRA Simulation CLI")
        print()
        print("Batch simulation:")
        print(
            "  python -m sim run "
            "--boards 20 --defect-rate 0.4"
        )
        print()
        print("Visual simulation (one board at a time on the belt):")
        print("  python -m sim visual --boards 3 --defect-rate 0.4")
        print("  python -m sim visual --view 3d   (open /simulator in the dashboard)")
        print()
        print("Audit a run's node event CSVs:")
        print("  python -m sim audit sim/output/runs/<run_id> [--api URL] [--show PCB-001]")
        print()
        print("Common options:")
        print("  --api URL              backend (default $INSPECTRA_API_URL or http://127.0.0.1:8000)")
        print("  --dataset deeppcb --deeppcb-dir DIR   real DeepPCB test pairs")
        print("  --seed N               reproducible boards and camera errors")
        print("  --headless             visual run without a window")
        print("  --port N               3D state server port (default 8765)")
        print()
        print("Install: pip install -r requirements.txt -r sim/requirements.txt")

        return 0

    command = sys.argv.pop(1)

    if command == "run":

        from sim.batch_runner import main

        return main()

    elif command == "visual":

        from sim.integrated import main

        # 1 when the run ended in ERROR, so scripts and CI see it.
        return main()

    elif command == "audit":

        from sim.event_audit import main

        return main()

    else:

        print(f"Unknown command: {command}")

        return 1


if __name__ == "__main__":

    raise SystemExit(main())
