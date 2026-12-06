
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
        print("Visual simulation:")
        print(
            "  python -m sim visual "
            "--boards 3 --defect-rate 0.4"
        )

        return 0

    command = sys.argv.pop(1)

    if command == "run":

        from sim.batch_runner import main

        return main()

    elif command == "visual":

        from sim.integrated import main

        main()

        return 0

    else:

        print(f"Unknown command: {command}")

        return 1


if __name__ == "__main__":

    raise SystemExit(main())
