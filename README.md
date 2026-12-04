# Ignition Designer themes

A theme picker for the Ignition Designer (8.1.28).

Start the Designer with one extra JVM argument and it adds three buttons to the main toolbar:
- a theme menu with 26 retro, light and dark themes
- a repaint button
- a default-theme button.

A theme recolors the Designer's look and feel, editors, tables and trees, icons and the
design canvas. Optionally, the menu bar is also colored by environment and a status-bar field names the environment.

The theme code is Jython. It ships as one jar containing:
- the theme modules
- a small loader
- a Java agent that applies the theme once the Designer window is up

## Quick start

1. Download `designerThemes.jar` from the [latest release](../../releases/latest).
2. Copy it to a path with no spaces and only ASCII characters, for example `C:/designer-themes/designerThemes.jar`.
3. In the Ignition Designer Launcher, open Manage > JVM arguments and add one line:

       -javaagent:C:/designer-themes/designerThemes.jar

4. Start the Designer from the launcher and open a project. A few seconds after the project loads, the toolbar gets
   the three buttons.

The release jar contains no gateway addresses and no environment names, so it applies the theme but shows no
environment. To add one, build your own jar (below).

## Show the environment (optional, set when you build)

To color the menu bar and name the environment, the theme needs to know which environment each gateway is. This repo
holds no hostnames and no environment names: you supply both when you build the jar.

1. Copy `environments.example.json` to `environments.json`. Git ignores every `*environments*.json` except the example.
2. Replace the example entries with your gateways. A key is the gateway address exactly as the launcher passes it
   (`javaws.sr.gateway.addr.0`). An address includes its port even when it is the default, as in
   `https://host:443`, and the build refuses one without. No path, no trailing slash; the match is exact, including
   case. A value has a `name` (1 to 16 letters, digits, `_` or `-`, starting with a letter or digit; shown in upper
   case) and a `color` (`#RRGGBB`). Several gateways can share a name if they give it the same color.
3. Build with `python3 build.py --environments environments.json`. A plain `python3 build.py` never includes the
   file, even when it sits beside the script, so only a build you name a file for contains your addresses.

A second Designer open on the same environment gets that color with its hue turned a step, and a number after the name
in the status field (for example `ALPHA #2`).

To see the exact address your launcher passes, install a jar built without an environments file and copy it from the
agent's log line (see Log and options, below).

A jar built with an environments file contains those addresses. Share it only where you would share the hostnames.

## Build

Needs a JDK 11 or newer (`javac`) and Python 3.

    python3 build.py                                      # writes dist/designerThemes.jar, no addresses
    python3 build.py out/designerThemes.jar               # somewhere else
    python3 build.py --environments environments.json     # with your gateways and environments

The build compiles the agent for Java 11, copies the modules unchanged (only the two tables in the `Environments`
module are filled in), and zips them with fixed timestamps, so the same inputs give the same jar. It writes the jar
beside the target and moves it into place; close every Designer that uses the jar first.

`python3 tests/test_designer_themes_jar.py` checks the build: it builds its own jars and tests their contents. It needs
`javac` and `python2.7` on PATH. Git ignores every `*.jar`, so a jar built with your addresses is not committed by
accident.

## How it works

`-javaagent` runs the agent's `premain` before the Designer's own `main`. The agent starts a daemon thread that waits
for the Designer window to show with its project loaded, waits 3 more seconds, then runs
`import designerthemes; designerthemes.Activate()` in the Designer's own script manager. `designerthemes` is the loader
in the jar. It gives each module the `lib` object and the `system` module as globals, and runs a module's code the
first time `lib.<Name>` is used; a module that fails to load is run again on its next use. `Activate` installs the theming layer, which can also be driven from the Designer's
Script Console:

    import designerthemes
    designerthemes.lib.Theming.Apply('dracula')   # same as picking it in the toolbar menu
    designerthemes.lib.Theming.Repaint()          # theme every window again
    designerthemes.lib.Theming.Revert()           # the default look

## Log and options

The agent appends a line to `%TEMP%\designerThemes.log` when it has something to report, prefixed with the date and the
Designer's process id: activated (with the gateway address it saw), failed with the cause, no window within the wait,
or not a Designer launch (a Vision client started with the same arguments). A Designer closed before its window shows
writes nothing.

Options go after the jar path, in seconds:

    -javaagent:C:/designer-themes/designerThemes.jar=wait=600,settle=5

The defaults are `wait=900` (how long to wait for the window) and `settle=3`. A value that is negative or not a number
uses the default.

## Limits

- A missing, moved or unreadable jar (one an antivirus scan is holding, for example) stops the Designer from starting.
  Remove the argument to recover.
- Close every Designer before replacing the jar. A running Designer reads each module from it on first use.
- A code change needs a rebuild and a Designer restart.
- The launcher's restart after a Java runtime download passes only memory, `javaws.*`, SSL, display and font
  arguments, so the agent does not load on that one launch (read from the launcher's classes, not exercised).
- Calling `Activate()` again reinstalls over the first install.

## Layout

    build.py                       builds the jar
    environments.example.json      placeholder gateways, names and colors
    src/DesignerThemesAgent.java   the -javaagent entry
    src/loader_template.py         the Jython loader; build.py fills in its module list
    modules/<Name>/code.py         the theme modules (Jython 2.7): Startup, Theming, Laf, Components, Renderers,
                                   Editors, Canvas, Icons, Palette, Themes, Kit, Environments
    tests/                         checks for the built jar, the loader, and names the modules use but never define
