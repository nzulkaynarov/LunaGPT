# The CAD worker of Luna: system libraries for headless FreeCAD and Blender, and the worker's own code.
# FreeCAD and Blender themselves are not in the image: scripts/cad-runtime.sh puts the pinned releases
# on the data disk, and docker-compose.yml mounts them read-only at /opt/freecad and /opt/blender.
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates python3 python3-venv poppler-utils \
      libgl1 libegl1 libglx-mesa0 libgl1-mesa-dri libgbm1 libopengl0 libglu1-mesa \
      libvulkan1 mesa-vulkan-drivers \
      libxkbcommon0 libxkbcommon-x11-0 libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 \
      libxcb-render-util0 libxcb-shape0 libxcb-xinerama0 libxcb-xkb1 libxcb-randr0 libxcb-xfixes0 \
      libx11-xcb1 libxi6 libxxf86vm1 libxfixes3 libxrender1 libsm6 libice6 libxext6 libxrandr2 \
      libfontconfig1 libfreetype6 libdbus-1-3 fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
RUN python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir "pydantic>=2.8,<3" "ezdxf>=1.4,<1.5" "reportlab>=4.2,<5"
COPY src/lunagpt/cad /app/src/lunagpt/cad
ENV PYTHONPATH=/app/src PYTHONUNBUFFERED=1 PATH="/opt/venv/bin:$PATH" HOME=/tmp/home
USER 1000:1000
CMD ["python3", "-m", "lunagpt.cad.worker"]
