FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
    ffmpeg libsm6 libxrender1 libxi6 libxxf86vm1 libxfixes3 libgl1 libglib2.0-0 \
    libegl1 libegl-mesa0 libgl1-mesa-dri libopengl0 \
    && rm -rf /var/lib/apt/lists/*

# Blender 4.5 LTS 由 compose 卷挂载宿主机 /opt/blender 提供（构建期不下载，规避直连被掐）
# 这里只建立符号链接；挂载在运行时生效
RUN ln -sf /opt/blender/blender /usr/local/bin/blender

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY core /app/core
COPY rag /app/rag
COPY monitor /app/monitor
COPY datasets /app/datasets

# 统一后端适配器所需：四条流水线的代码与资源（运行时目录由 .dockerignore 排除）
COPY paths.py /app/paths.py
COPY cloudflow /app/cloudflow
COPY animeflow /app/animeflow
COPY videodemo /app/videodemo
COPY animefactory /app/animefactory

ENV WORKBENCH_HOME=/app WORKBENCH_OUT=/data/out
RUN mkdir -p /data/out
EXPOSE 8090
CMD ["python", "-m", "uvicorn", "core.api:app", "--host", "0.0.0.0", "--port", "8090"]
