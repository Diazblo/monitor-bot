# monitor-bot

Cross-platform Telegram monitoring bot for **Linux**, **Windows**, and **Yocto Linux (Raspberry Pi)**.

## Configuration
On first run, `monitor-bot.py` automatically creates `config.json` with default parameters in the working directory (`~/config.json` when run via `monitor-bot.service`, i.e., `/home/<user>/config.json` on desktop Linux or `/home/root/config.json` on Yocto). Fill in:
- `telegram_bot_token` — bot token from `@BotFather`
- `chat_id` — your numeric Telegram chat ID

> The bot exits immediately with an error if `telegram_bot_token` or `chat_id` is empty. Existing `config.json` files are preserved and any newly added default keys are backfilled automatically.

## Linux (Desktop / Server)
```bash
chmod +x install-linux.sh
./install-linux.sh
```
Installs `requirements.txt` globally, copies `monitor-bot.py` to `/usr/bin/monitor-bot.py`, and installs/enables the unmodified `monitor-bot.service` as a user systemd service (`~/.config/systemd/user/monitor-bot.service`, reading `~/config.json`).

## Windows
Run `install-windows.bat` as **Administrator** (requires [NSSM](https://nssm.cc/download) and `python` in `PATH`):
```bat
install-windows.bat
```
Installs `requirements.txt` globally and reinstalls the `monitor-bot` Windows service via NSSM with `AppDirectory=%USERPROFILE%` (reads `%USERPROFILE%\config.json`) and logs in `%USERPROFILE%\data\`.

## Yocto (Raspberry Pi)
Keep Yocto metadata in your `meta-rpi-app` layer (not in this app repo) and use the complete recipe below as `recipes-app/monitor-bot/monitor-bot.bb` (alongside `files/monitor-bot.service`):

```bitbake
    # ============================================================
    # RECIPE METADATA
    # ============================================================

    # Short description of the software package.
    # Used by package management tools and build metadata.
    SUMMARY = "Monitor Bot Python Application"

    # Detailed description of the application.
    DESCRIPTION = "Monitoring application running as a systemd service"

    # Software license.
    # CLOSED indicates proprietary software without an
    # open-source license declaration.
    LICENSE = "CLOSED"


    # ============================================================
    # SOURCE FILES
    # ============================================================

    # SRC_URI specifies all the files required by this recipe.
    #
    # git:// fetches the shared monitor-bot repo from GitHub.
    # file:// tells BitBake to find monitor-bot.service locally
    # in the recipe's 'files/' directory.
    #
    # Expected structure:
    #
    # monitor-bot/
    # ├── monitor-bot.bb
    # └── files/
    #     └── monitor-bot.service

    SRC_URI = " \
        git://github.com/Diazblo/monitor-bot.git;protocol=https;branch=main \
        file://monitor-bot.service \
    "

    # Update SRCREV after pushing new commits (or use "${AUTOREV}" during dev).
    SRCREV = "29a70b7ed8f8687656684ae05fc64aee18d16453"
    PV = "1.0+git${SRCPV}"

    # Source directory after git unpack
    S = "${WORKDIR}/git"


    # ============================================================
    # RUNTIME DEPENDENCIES
    # ============================================================

    # RDEPENDS specifies packages required at runtime.
    #
    # ${PN} represents the package name.
    # In this recipe, PN = monitor-bot.
    #
    # python3-modules provides Python's standard library modules.
    #
    # This ensures the required Python runtime components are
    # included when monitor-bot is installed.

    RDEPENDS:${PN} += "python3-modules"


    # ============================================================
    # SYSTEMD INTEGRATION
    # ============================================================

    # Inherit the systemd class.
    #
    # This provides standard integration between the recipe
    # and systemd service management.
    #
    # The class handles service installation checks,
    # automatic enablement and package integration.

    inherit systemd


    # Name of the systemd service file installed by this recipe.
    #
    # The service file must be installed under
    # ${systemd_system_unitdir}.
    #
    # ${PN} identifies the package that owns this service.

    SYSTEMD_SERVICE:${PN} = "monitor-bot.service"


    # Automatically enable the service during image/package
    # installation.
    #
    # The service will be configured to start automatically
    # during system boot.

    SYSTEMD_AUTO_ENABLE:${PN} = "enable"


    # ============================================================
    # INSTALLATION TASK
    # ============================================================

    # do_install is a standard BitBake task.
    #
    # Its responsibility is to install the application files
    # into a temporary destination directory (${D}).
    #
    # IMPORTANT:
    # ${D} is NOT the actual target root filesystem.
    # It is a staging directory used by the packaging process.
    #
    # BitBake subsequently packages the installed files.

    do_install() {

        # --------------------------------------------------------
        # Install Python application
        # --------------------------------------------------------

        # Create the target application's binary directory.
        #
        # ${bindir} normally resolves to /usr/bin.
        #
        # install -d creates the directory if it doesn't exist.

        install -d ${D}${bindir}


        # Copy the Python application into /usr/bin.
        #
        # -m 0755 sets file permissions:
        #
        # Owner: Read + Write + Execute
        # Group: Read + Execute
        # Others: Read + Execute
        #
        # Source:      ${S}/monitor-bot.py
        # Destination: ${D}/usr/bin/monitor-bot.py

        install -m 0755 ${S}/monitor-bot.py \
            ${D}${bindir}/monitor-bot.py


        # --------------------------------------------------------
        # Install systemd service
        # --------------------------------------------------------

        # Create systemd service directory.
        #
        # ${systemd_system_unitdir} normally resolves to:
        # /usr/lib/systemd/system
        #
        # The actual location is determined by the Yocto
        # distribution configuration.

        install -d ${D}${systemd_system_unitdir}


        # Copy the systemd service file.
        #
        # -m 0644 sets read/write permissions for owner
        # and read permissions for group and others.
        #
        # Systemd service files do not need executable permission.

        install -m 0644 ${WORKDIR}/monitor-bot.service \
            ${D}${systemd_system_unitdir}/monitor-bot.service
    }


    RDEPENDS:${PN} += " \
        python3-opencv \
        python3-numpy \
        python3-pytelegrambotapi \
        python3-sounddevice \
        python3-pydub \
        python3-psutil \
        portaudio-v19 \
        libsndfile1 \
        alsa-lib \
        alsa-utils \
        python3-pip \
        python3-setuptools \
        python3-wheel \
    "
```

