# XY Plotter Studio

Desktop application (Tkinter). Python 3.11+ with Tkinter. No Pixi or web server.

From the directory containing `main.py`:

```sh
python -m pip install -r requirements.txt
python main.py
```

Choose an image to generate a simulation job, or open a previously generated job JSON. In the Studio window, click Play to animate the toolpath. To open the built-in offline demo directly:

```sh
python main.py demo
```

The demo creates its own sample files in `output/demo/`. To open a saved job:

```sh
python main.py monitor path/to/job.json --mock
```

Tkinter is included in typical Windows python.org installations. To check it, run `python -m tkinter`. On Ubuntu/Debian, install `python3-tk` if it is missing; a graphical display is also required.

## CNC engine

The image conversion, G-code generation, serial sender, execution event handling and playback are retained. `my_machine.json` is the original machine profile, not verified against physical hardware. The simulation profile must never be sent to hardware. Check the machine configuration and work area before any physical movement; the GUI's offline playback does not connect to a machine. For CLI options, run `python main.py --help` or `python main.py send --help`.
