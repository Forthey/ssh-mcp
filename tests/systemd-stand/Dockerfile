FROM ubuntu:24.04
ENV container=docker
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends systemd openssh-server \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --shell /bin/sh --groups systemd-journal diagnostics \
    && mkdir -p /srv/artifacts \
    && printf 'ssh-mcp\000artifact\377\n' > /srv/artifacts/control.bin \
    && printf '%s\n' 'PasswordAuthentication yes' 'KbdInteractiveAuthentication no' 'PermitRootLogin no' 'DisableForwarding yes' 'AllowUsers diagnostics' > /etc/ssh/sshd_config.d/01-mvp.conf \
    && rm -f /etc/ssh/ssh_host_* \
    && systemctl disable ssh.socket \
    && systemctl enable ssh.service
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends dbus \
    && rm -rf /var/lib/apt/lists/*
COPY ssh-mcp-demo.service /etc/systemd/system/
RUN mkdir -p /etc/systemd/system/ssh.service.d \
    && printf '%s\n' '[Service]' 'ExecStartPre=' 'ExecStartPre=/usr/bin/ssh-keygen -A' 'ExecStartPre=/usr/sbin/sshd -t' > /etc/systemd/system/ssh.service.d/keys.conf
STOPSIGNAL SIGRTMIN+3
CMD ["/lib/systemd/systemd"]
