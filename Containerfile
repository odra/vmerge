FROM quay.io/fedora/fedora:45

# ffmpeg with libx264 comes from RPM Fusion (Fedora's ffmpeg-free lacks it).
RUN dnf install -y \
        "https://mirrors.rpmfusion.org/free/fedora/rpmfusion-free-release-$(rpm -E %fedora).noarch.rpm" \
    && dnf install -y --allowerasing \
        ffmpeg \
        python3 \
        python3-pyyaml \
    && dnf clean all \
    && rm -rf /var/cache/dnf

COPY vmerge.py /usr/local/bin/vmerge
RUN chmod 0755 /usr/local/bin/vmerge \
    && ffmpeg -hide_banner -encoders 2>/dev/null | grep -q libx264

# Mount your videos (and YAML) here.
WORKDIR /work

ENTRYPOINT ["/usr/local/bin/vmerge"]
CMD ["--help"]
