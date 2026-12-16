# Reach code sandbox: Python with data and document tools. Built by the installer ("Rebuild the code sandbox" in
# the Start menu builds it again).
# Each chat gets its own container from this image, with no network, no access to the PC's files,
# a read-only system, limits on memory, CPU and processes, and a private /work folder that is wiped
# when the container is removed (after an hour without use).
FROM python:3.13-slim

ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    MPLBACKEND=Agg MPLCONFIGDIR=/tmp/mpl HOME=/tmp

RUN pip install \
      numpy pandas matplotlib pillow \
      python-docx openpyxl python-pptx xlsxwriter reportlab lxml \
 && useradd --uid 1000 --create-home --home-dir /home/sandbox sandbox \
 && mkdir -p /opt/reach /opt/mpl

COPY runner.py reach_check.py /opt/reach/
ENV PYTHONPATH=/opt/reach

# build matplotlib's font list once, so the first chart in a chat is quick
RUN MPLCONFIGDIR=/opt/mpl python -c "import matplotlib.pyplot as plt; plt.plot([1, 2]); plt.savefig('/tmp/x.png')" \
 && rm -f /tmp/x.png && chmod -R a+rX /opt/mpl /opt/reach

USER 1000:1000
WORKDIR /work
CMD ["sh", "-c", "cp -r /opt/mpl /tmp/mpl 2>/dev/null; exec sleep infinity"]
