import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from PySide6.QtCore import QDir, QLockFile
from PySide6.QtNetwork import QLocalServer, QLocalSocket


class Instance(QLocalServer):
    def __init__(self):
        super().__init__()
        self.name = f"FootageFinder-{uuid5(NAMESPACE_URL, Path.home().as_uri())}"
        self.lock = QLockFile(str(Path(QDir.tempPath()) / f"{self.name}.lock"))
        self.lock.setStaleLockTime(0)
        self.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)

    def notify(self, folders):
        socket = QLocalSocket()
        socket.connectToServer(self.name)
        if not socket.waitForConnected():
            return socket.error().value
        paths = [str(Path(folder).absolute()) for folder in folders]
        socket.write(json.dumps(paths).encode() + b"\n")
        while socket.bytesToWrite():
            if not socket.waitForBytesWritten():
                return socket.error().value
        socket.disconnectFromServer()
        return 0

    def attach(self, window):
        def accept():
            socket = self.nextPendingConnection()

            def receive():
                if socket.canReadLine():
                    folders = json.loads(bytes(socket.readLine()))
                    window.restore_from_tray()
                    if folders:
                        window.sources.add_folders(folders)
                    socket.deleteLater()

            socket.readyRead.connect(receive)
            receive()

        self.newConnection.connect(accept)
        while self.hasPendingConnections():
            accept()
