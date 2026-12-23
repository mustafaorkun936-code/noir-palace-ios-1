"""Native iOS app host, displaying the local site in the embedded WKWebView."""
import html
import traceback
import toga
from toga.style import Pack
from .ios_service import LocalService, local_navigation


class NoirPalace(toga.App):
    def startup(self):
        self.service=None
        self.main_window=toga.MainWindow(title=self.formal_name)
        try:
            self.service=LocalService(self.paths.data)
            address=self.service.start()
            self.webview=toga.WebView(url=address,style=Pack(flex=1),on_navigation_starting=self.allow_navigation)
            self.main_window.content=toga.Box(children=[self.webview],style=Pack(direction='column',flex=1,background_color='#100c16'))
        except Exception as exc:
            # Never present a false successful launch or a login pretending
            # that the account service is connected.
            if self.service:
                self.service.stop()
            try:
                self.paths.data.mkdir(parents=True,exist_ok=True)
                (self.paths.data/'startup_error.log').write_text(traceback.format_exc(),encoding='utf-8')
            except OSError:
                pass
            self.webview=toga.WebView(content='<html><body style="background:#100c16;color:#e3c88e;font:18px system-ui;padding:24px"><h1>NOIR PALACE</h1><p>Yerel uygulama başlatılamadı / Unable to start local app / Impossible de démarrer.</p><p>'+html.escape(str(exc))+'</p></body></html>',style=Pack(flex=1))
            self.main_window.content=toga.Box(children=[self.webview],style=Pack(direction='column',flex=1,background_color='#100c16'))
        self.main_window.show()

    def allow_navigation(self,widget,url,**kwargs):
        return self.service is not None and local_navigation(url,self.service.port)

    def on_exit(self):
        if self.service:
            self.service.stop()
        return True


def main():
    return NoirPalace()
