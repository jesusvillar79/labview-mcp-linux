#!/usr/bin/env python3
"""Exporta un .docx a PDF con LibreOffice sin ventana, actualizando antes el índice (TOC).

    /usr/bin/python3 docx2pdf_lo.py <entrada.docx> <salida.pdf> <carpeta_de_trabajo>

Corre con el python3 DEL SISTEMA (el módulo uno lo instala LibreOffice, no está en el .venv).
Usa un perfil propio de LibreOffice en <carpeta_de_trabajo>, así no choca con un LibreOffice
que el usuario tenga abierto. El .docx no se modifica.
"""
import os
import subprocess
import sys
import time

import uno
from com.sun.star.beans import PropertyValue
from com.sun.star.connection import NoConnectException


def prop(name, value):
    p = PropertyValue()
    p.Name, p.Value = name, value
    return p


def main(src, dst, work):
    os.makedirs(work, exist_ok=True)
    pipe = "lvmcp_lo_%d" % os.getpid()
    office = subprocess.Popen(
        ["soffice", "-env:UserInstallation=" + uno.systemPathToFileUrl(os.path.join(work, "profile")),
         "--headless", "--invisible", "--nologo", "--norestore", "--nodefault",
         "--accept=pipe,name=%s;urp;" % pipe],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        local = uno.getComponentContext()
        resolver = local.ServiceManager.createInstanceWithContext(
            "com.sun.star.bridge.UnoUrlResolver", local)
        ctx = None
        for _ in range(120):
            try:
                ctx = resolver.resolve("uno:pipe,name=%s;urp;StarOffice.ComponentContext" % pipe)
                break
            except NoConnectException:
                time.sleep(0.5)
        if ctx is None:
            print("LibreOffice no respondió", file=sys.stderr)
            return 2
        desktop = ctx.ServiceManager.createInstanceWithContext("com.sun.star.frame.Desktop", ctx)
        doc = desktop.loadComponentFromURL(uno.systemPathToFileUrl(os.path.abspath(src)),
                                           "_blank", 0, (prop("Hidden", True),
                                                         prop("ReadOnly", True)))
        n = 0
        indexes = doc.getDocumentIndexes()
        for i in range(indexes.getCount()):
            indexes.getByIndex(i).update()
            n += 1
        doc.getTextFields().refresh()
        doc.storeToURL(uno.systemPathToFileUrl(os.path.abspath(dst)),
                       (prop("FilterName", "writer_pdf_Export"),))
        pages = doc.getCurrentController().getPropertyValue("PageCount")
        doc.close(True)
        print("pdf %s (%d páginas, %d índices actualizados)" % (dst, pages, n))
        try:
            desktop.terminate()
        except Exception:
            pass
        return 0
    finally:
        try:
            office.wait(timeout=20)
        except subprocess.TimeoutExpired:
            office.kill()


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:4]))
