// Jarvis.app : Jarvis dans sa propre fenêtre, sur un Mac. Fabriquée par deploy/mac/jarvis-app.sh (swiftc).
// - À l'ouverture : tunnel SSH vers la VM (jarvis-tunnel.sh, relancé après chaque coupure), puis la page de Jarvis.
// - Fermer la fenêtre la cache (les notifications continuent) ; clic sur l'icône : elle revient ; Quitter arrête le tunnel.
// - Ce que le navigateur faisait seul est refait ici : liens externes dans le navigateur par défaut, fenêtres à part
//   (Flow Digger), confirm/alert/prompt, choix de fichiers, téléchargements, et l'API Notification de la page,
//   reliée aux notifications de macOS (static/notify.js s'en sert tel quel, la vue web n'ayant pas de Web Push).
// Hôte SSH et ports : clés JarvisHost et JarvisPorts d'Info.plist ; le premier port est celui de Jarvis.
// JarvisDir (facultatif) : dossier de Jarvis sur la VM ; l'app l'y lance s'il ne tourne pas (jarvis-tunnel.sh).
import Cocoa
import UserNotifications
import WebKit

let info = Bundle.main.infoDictionary ?? [:]
let sshHost = info["JarvisHost"] as? String ?? ""
let ports = (info["JarvisPorts"] as? String ?? "8765").split(separator: " ").map(String.init)
let home = URL(string: "http://localhost:\(ports.first ?? "8765")/")!

/// API Notification de la page : `new Notification`, `permission`, `requestPermission`, `onclick`, `close`.
func notificationShim(permission: String) -> String {
    """
    (function () {
      const post = (m) => window.webkit.messageHandlers.jarvis.postMessage(m);
      const live = {}, waiting = [];
      let seq = 0;
      class JarvisNotification {
        constructor(title, options = {}) {
          this.id = Date.now() + "-" + (++seq);
          live[this.id] = this;
          post({ type: "notify", id: this.id, title: String(title), body: options.body || "", tag: options.tag || "" });
        }
        close() { delete live[this.id]; }
        static requestPermission(done) {
          return new Promise((resolve) => { waiting.push(resolve); post({ type: "permission" }); })
            .then((p) => { if (done) done(p); return p; });
        }
      }
      JarvisNotification.permission = "\(permission)";
      window.Notification = JarvisNotification;
      window.__jarvisNative = {
        permission(p) {
          JarvisNotification.permission = p;
          waiting.splice(0).forEach((resolve) => resolve(p));
          document.dispatchEvent(new CustomEvent("jarvis:permission"));
        },
        clicked(id) { const n = live[id]; if (n && n.onclick) n.onclick(); },
      };
    })();
    """
}

/// Écran de chargement : les étapes du lancement (jarvis-tunnel.sh, lignes « » … »), dont les vérifications que Jarvis
/// affiche à son démarrage sur la VM. `add(texte)` en ajoute une ; le premier caractère dit son état (✓, ✗, …).
func waitingPage(steps: [String]) -> String {
    let known = (try? JSONSerialization.data(withJSONObject: steps)).flatMap { String(data: $0, encoding: .utf8) } ?? "[]"
    return """
    <!doctype html><meta charset="utf-8"><title>Jarvis</title>
    <style>
      body { margin: 0; height: 100vh; display: grid; place-items: center; background: #001235; color: #fff; font: 15px -apple-system; }
      main { width: min(560px, 80vw); }
      h1 { font-size: 22px; font-weight: 600; margin: 0 0 4px; }
      p { opacity: .6; margin: 0 0 22px; }
      ul { list-style: none; margin: 0; padding: 0; }
      li { display: flex; gap: 10px; padding: 5px 0; line-height: 1.35; animation: in .25s ease-out; }
      li b { flex: none; width: 18px; text-align: center; font-weight: 600; }
      li.ok b { color: #5fd38d; } li.ko b { color: #ff8a7a; } li.ko { opacity: .85; }
      li.run b { animation: spin 1s linear infinite; display: inline-block; }
      @keyframes in { from { opacity: 0; transform: translateY(4px); } }
      @keyframes spin { to { transform: rotate(360deg); } }
      @media (prefers-reduced-motion: reduce) { li, li.run b { animation: none; } }
    </style>
    <main><h1>Jarvis</h1><p>Démarrage sur \(sshHost)</p><ul id="steps"></ul></main>
    <script>
      const list = document.getElementById("steps");
      function add(text) {
        const mark = text[0], kind = mark === "✓" ? "ok" : mark === "✗" ? "ko" : "run";
        list.querySelectorAll("li.run").forEach((li) => { li.className = "ok"; li.firstChild.textContent = "✓"; });  // l'étape d'avant est finie
        const li = document.createElement("li"), b = document.createElement("b"), span = document.createElement("span");
        li.className = kind; b.textContent = kind === "run" ? "◌" : mark; span.textContent = text.slice(1).trim();
        li.append(b, span); list.append(li);
      }
      const known = \(known);
      known.length ? known.forEach(add) : add("… Connexion à Jarvis");
    </script>
    """
}

final class App: NSObject, NSApplicationDelegate, NSWindowDelegate, WKUIDelegate, WKNavigationDelegate,
    WKScriptMessageHandler, WKDownloadDelegate, UNUserNotificationCenterDelegate {
    var window: NSWindow!
    var webView: WKWebView!
    var titles: [ObjectIdentifier: NSKeyValueObservation] = [:]
    var openedFrom: [ObjectIdentifier: URL] = [:]  // adresse qui a ouvert chaque fenêtre à part
    var children: [NSWindow] = []  // fenêtres à part ouvertes par la page (Flow Digger, Cmd+clic)
    var tunnel: Process?
    var probe: Timer?
    var pending = home  // page à ouvrir dès que Jarvis répond
    var steps: [String] = []  // étapes du lancement, montrées sur l'écran de chargement
    var lastStep = Date.distantPast
    var permission = "default"  // notifications : celle de macOS, telle que les pages la voient
    let configuration = WKWebViewConfiguration()
    let center = UNUserNotificationCenter.current()

    // MARK: Démarrage et arrêt

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenu()
        startTunnel()
        center.delegate = self
        configuration.userContentController.add(self, name: "jarvis")
        webView = makeWebView(configuration)
        webView.allowsBackForwardNavigationGestures = true
        window = makeWindow(webView, size: NSSize(width: 1440, height: 900))
        window.setFrameAutosaveName("Jarvis")
        window.isReleasedWhenClosed = false  // fermer = cacher : la page continue de relever les notifications
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        center.getNotificationSettings { settings in
            DispatchQueue.main.async {
                self.installShim(Self.permission(settings.authorizationStatus))
                self.waitForJarvis()
            }
        }
    }

    func applicationWillTerminate(_ notification: Notification) { tunnel?.terminate() }

    func applicationDidBecomeActive(_ notification: Notification) { refreshPermission() }  // changée dans Réglages Système ?

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        window.makeKeyAndOrderFront(nil)
        return true
    }

    func startTunnel() {
        guard !sshHost.isEmpty, let script = Bundle.main.path(forResource: "jarvis-tunnel", ofType: "sh") else { return }
        let log = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/jarvis-tunnel.log")
        if !FileManager.default.fileExists(atPath: log.path) { FileManager.default.createFile(atPath: log.path, contents: nil) }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/sh")
        process.arguments = [script, sshHost] + ports
        if let folder = info["JarvisDir"] as? String, !folder.isEmpty {  // dossier de Jarvis sur la VM : lancé s'il ne tourne pas
            process.environment = ProcessInfo.processInfo.environment.merging(["JARVIS_VM_DIR": folder]) { _, new in new }
        }
        // Sortie du script : recopiée dans le journal ; ses lignes « » … » sont les étapes de l'écran de chargement.
        let handle = try? FileHandle(forWritingTo: log)
        handle?.seekToEndOfFile()
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = pipe
        var rest = ""
        pipe.fileHandleForReading.readabilityHandler = { reader in
            let data = reader.availableData
            guard !data.isEmpty else { reader.readabilityHandler = nil; return }
            handle?.seekToEndOfFile()  // le journal peut avoir été vidé entre-temps
            handle?.write(data)
            rest += String(decoding: data, as: UTF8.self)
            var lines = rest.components(separatedBy: "\n")
            rest = lines.removeLast()
            let found = lines.filter { $0.hasPrefix("» ") }.map { String($0.dropFirst(2)) }
            if !found.isEmpty { DispatchQueue.main.async { found.forEach(self.addStep) } }
        }
        try? process.run()
        tunnel = process
    }

    func addStep(_ step: String) {
        steps.append(step)
        lastStep = Date()
        guard probe != nil, let json = try? JSONSerialization.data(withJSONObject: [step]),
              let list = String(data: json, encoding: .utf8) else { return }
        webView.evaluateJavaScript("\(list).forEach(add)")
    }

    /// Page d'attente, puis la page demandée dès que Jarvis répond (tunnel pas encore ouvert, coupure, Jarvis relancé).
    func waitForJarvis() {
        guard probe == nil else { return }
        webView.loadHTMLString(waitingPage(steps: steps), baseURL: nil)
        probe = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { _ in
            var request = URLRequest(url: home, timeoutInterval: 2)
            request.httpMethod = "HEAD"
            URLSession.shared.dataTask(with: request) { _, response, _ in
                guard response is HTTPURLResponse else { return }
                DispatchQueue.main.async {
                    // La dernière étape reste lisible un instant avant la page.
                    guard self.probe != nil, Date().timeIntervalSince(self.lastStep) > 1.2 else { return }
                    self.probe?.invalidate()
                    self.probe = nil
                    self.webView.load(URLRequest(url: self.pending))
                    self.pending = home
                }
            }.resume()
        }
    }

    // MARK: Fenêtres et menus

    func makeWebView(_ configuration: WKWebViewConfiguration) -> WKWebView {
        let view = WKWebView(frame: .zero, configuration: configuration)
        view.uiDelegate = self
        view.navigationDelegate = self
        if #available(macOS 13.3, *) { view.isInspectable = true }
        return view
    }

    func makeWindow(_ content: WKWebView, size: NSSize) -> NSWindow {
        let made = NSWindow(contentRect: NSRect(origin: .zero, size: size),
                            styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        made.title = "Jarvis"
        made.contentView = content
        titles[ObjectIdentifier(made)] = content.observe(\.title) { [weak made] view, _ in  // le titre de la page (Flow Digger, InteCG, fiche…)
            made?.title = (view.title ?? "").isEmpty ? "Jarvis" : view.title!
        }
        made.center()
        made.delegate = self
        return made
    }

    func windowWillClose(_ notification: Notification) {
        guard let closed = notification.object as? NSWindow else { return }
        guard closed !== window else { return }  // la fenêtre principale est seulement cachée
        children.removeAll { $0 === closed }
        titles[ObjectIdentifier(closed)] = nil
        openedFrom[ObjectIdentifier(closed)] = nil
    }

    func buildMenu() {
        func menu(_ title: String, _ items: [(String, Selector, String)]) -> NSMenuItem {
            let submenu = NSMenu(title: title)
            for (label, action, key) in items {
                if label.isEmpty { submenu.addItem(.separator()) } else { submenu.addItem(withTitle: label, action: action, keyEquivalent: key) }
            }
            let item = NSMenuItem()
            item.submenu = submenu
            return item
        }
        let none = #selector(NSObject.doesNotRecognizeSelector(_:))
        let bar = NSMenu()
        bar.addItem(menu("Jarvis", [("Masquer Jarvis", #selector(NSApplication.hide(_:)), "h"), ("", none, ""),
                                    ("Quitter Jarvis", #selector(NSApplication.terminate(_:)), "q")]))
        bar.addItem(menu("Édition", [("Annuler", Selector(("undo:")), "z"), ("Rétablir", Selector(("redo:")), "Z"), ("", none, ""),
                                     ("Couper", #selector(NSText.cut(_:)), "x"), ("Copier", #selector(NSText.copy(_:)), "c"),
                                     ("Coller", #selector(NSText.paste(_:)), "v"), ("Tout sélectionner", #selector(NSText.selectAll(_:)), "a")]))
        bar.addItem(menu("Présentation", [("Recharger", #selector(WKWebView.reload(_:)), "r"), ("Accueil", #selector(goHome), "H"), ("", none, ""),
                                          ("Page précédente", #selector(WKWebView.goBack(_:)), "["), ("Page suivante", #selector(WKWebView.goForward(_:)), "]")]))
        bar.addItem(menu("Fenêtre", [("Réduire", #selector(NSWindow.performMiniaturize(_:)), "m"), ("Fermer", #selector(NSWindow.performClose(_:)), "w"),
                                     ("", none, ""), ("Jarvis", #selector(showMain), "0")]))
        NSApp.mainMenu = bar
    }

    @objc func goHome() { showMain(); webView.load(URLRequest(url: home)) }
    @objc func showMain() { window.makeKeyAndOrderFront(nil) }

    // MARK: Navigation : liens externes dans le navigateur, attente quand Jarvis ne répond plus, téléchargements

    static func isJarvis(_ url: URL) -> Bool {
        ["localhost", "127.0.0.1"].contains(url.host ?? "") && url.port == home.port
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, preferences: WKWebpagePreferences,
                 decisionHandler: @escaping (WKNavigationActionPolicy, WKWebpagePreferences) -> Void) {
        guard let url = action.request.url, let scheme = url.scheme?.lowercased() else { return decisionHandler(.allow, preferences) }
        if action.shouldPerformDownload { return decisionHandler(.download, preferences) }
        let web = scheme == "http" || scheme == "https"
        let external = web ? (webView === self.webView && action.targetFrame?.isMainFrame == true && action.navigationType == .linkActivated
                              && !["localhost", "127.0.0.1"].contains(url.host ?? ""))
                           : !["about", "blob", "data", "file", "javascript"].contains(scheme)  // mailto:, slack:…
        if external {
            NSWorkspace.shared.open(url)
            return decisionHandler(.cancel, preferences)
        }
        decisionHandler(.allow, preferences)
    }

    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        decisionHandler(response.canShowMIMEType ? .allow : .download)
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        let failure = error as NSError
        guard webView === self.webView, failure.domain == NSURLErrorDomain, failure.code != NSURLErrorCancelled else { return }
        if let url = failure.userInfo[NSURLErrorFailingURLErrorKey] as? URL, Self.isJarvis(url) { pending = url }
        waitForJarvis()
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { webView.reload() }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) { download.delegate = self }
    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) { download.delegate = self }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                  completionHandler: @escaping (URL?) -> Void) {
        let folder = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask)[0]
        var target = folder.appendingPathComponent(suggestedFilename)
        var copy = 1
        while FileManager.default.fileExists(atPath: target.path) {  // « fichier 2.csv », comme le navigateur
            copy += 1
            let name = (suggestedFilename as NSString).deletingPathExtension, ext = (suggestedFilename as NSString).pathExtension
            target = folder.appendingPathComponent(ext.isEmpty ? "\(name) \(copy)" : "\(name) \(copy).\(ext)")
        }
        downloads[ObjectIdentifier(download)] = target
        completionHandler(target)
    }

    var downloads: [ObjectIdentifier: URL] = [:]

    func downloadDidFinish(_ download: WKDownload) {
        if let file = downloads.removeValue(forKey: ObjectIdentifier(download)) { NSWorkspace.shared.activateFileViewerSelecting([file]) }
    }

    // MARK: Ce que la page demande au navigateur : fenêtres, dialogues, fichiers

    /// `target="_blank"` et `window.open` : une autre adresse que Jarvis part dans le navigateur par défaut ; une page de
    /// Jarvis, ou un formulaire envoyé dans sa propre fenêtre (Flow Digger, InteCG), s'ouvre dans une fenêtre de l'app.
    /// `window.open("")` (fenêtre vide que base.html prépare avant d'y envoyer le formulaire) est refusé : la vue web ne
    /// retrouve pas cette fenêtre par son nom et en ouvrait une seconde pour le formulaire, la première restant vide.
    /// Ces fenêtres sont des onglets de la fenêtre de Jarvis ; un second clic sur le même outil remplace son onglet.
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for action: WKNavigationAction,
                 windowFeatures: WKWindowFeatures) -> WKWebView? {
        let url = action.request.url
        let blank = url == nil || url!.absoluteString.isEmpty || url!.scheme == "about"
        guard let url, !blank else { return nil }
        if !Self.isJarvis(url) {
            NSWorkspace.shared.open(url)
            return nil
        }
        children.filter { openedFrom[ObjectIdentifier($0)] == url }.forEach { $0.close() }
        let child = makeWebView(configuration)
        let size = NSSize(width: windowFeatures.width?.doubleValue ?? 1440, height: windowFeatures.height?.doubleValue ?? 900)
        let opened = makeWindow(child, size: size)
        opened.isReleasedWhenClosed = false
        openedFrom[ObjectIdentifier(opened)] = url
        children.append(opened)
        // Un onglet de la fenêtre de Jarvis (onglets de macOS), au nom de sa page, plutôt qu'une fenêtre de plus.
        let host = webView.window ?? window!
        host.tabbingMode = .preferred
        opened.tabbingMode = .preferred
        host.addTabbedWindow(opened, ordered: .above)
        opened.makeKeyAndOrderFront(nil)
        return child
    }

    func webViewDidClose(_ webView: WKWebView) { webView.window?.close() }

    func alert(_ message: String, buttons: [String], field: NSTextField? = nil) -> Bool {
        let box = NSAlert()
        box.messageText = "Jarvis"
        box.informativeText = message
        buttons.forEach { box.addButton(withTitle: $0) }
        box.accessoryView = field
        box.window.initialFirstResponder = field
        return box.runModal() == .alertFirstButtonReturn
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping () -> Void) {
        _ = alert(message, buttons: ["OK"])
        completionHandler()
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping (Bool) -> Void) {
        completionHandler(alert(message, buttons: ["OK", "Annuler"]))
    }

    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String, defaultText: String?,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (String?) -> Void) {
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 300, height: 24))
        field.stringValue = defaultText ?? ""
        completionHandler(alert(prompt, buttons: ["OK", "Annuler"], field: field) ? field.stringValue : nil)
    }

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = parameters.allowsDirectories
        completionHandler(panel.runModal() == .OK ? panel.urls : nil)
    }

    // MARK: Notifications : l'API Notification de la page, reliée à celles de macOS

    static func permission(_ status: UNAuthorizationStatus) -> String {
        switch status {
        case .notDetermined: return "default"
        case .denied: return "denied"
        default: return "granted"
        }
    }

    /// Relit la permission dans macOS ; si elle a changé (ou `force` : une page attend la réponse), la page l'apprend.
    func refreshPermission(force: Bool = false) {
        center.getNotificationSettings { settings in
            DispatchQueue.main.async {
                let now = Self.permission(settings.authorizationStatus)
                guard force || now != self.permission else { return }
                self.installShim(now)
                self.webView?.evaluateJavaScript("window.__jarvisNative && __jarvisNative.permission('\(now)')")
            }
        }
    }

    /// L'API est posée avant les scripts de chaque page, avec la permission du moment.
    func installShim(_ permission: String) {
        self.permission = permission
        let controller = configuration.userContentController
        controller.removeAllUserScripts()
        controller.addUserScript(WKUserScript(source: notificationShim(permission: permission), injectionTime: .atDocumentStart, forMainFrameOnly: true))
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: String], let type = body["type"] else { return }
        if type == "permission" {
            // macOS pose la question dans une bannière : la réponse peut venir bien après, on la guette deux minutes.
            // Déjà refusées : macOS ne repose pas la question, on ouvre son réglage des notifications de Jarvis.
            center.requestAuthorization(options: [.alert, .sound]) { _, _ in
                DispatchQueue.main.async {
                    if self.permission == "denied", let id = Bundle.main.bundleIdentifier,
                       let settings = URL(string: "x-apple.systempreferences:com.apple.Notifications-Settings.extension?id=\(id)") {
                        NSWorkspace.shared.open(settings)
                    }
                    self.refreshPermission(force: true)
                    var checks = 0
                    Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { timer in
                        checks += 1
                        if checks >= 60 || self.permission == "granted" { timer.invalidate() } else { self.refreshPermission() }
                    }
                }
            }
        } else if type == "notify", let id = body["id"] {
            let content = UNMutableNotificationContent()
            content.title = body["title"] ?? "Jarvis"
            content.body = body["body"] ?? ""
            content.sound = .default
            content.userInfo = ["id": id]
            let tag = body["tag"] ?? ""  // même étiquette : la notification remplace la précédente, comme dans le navigateur
            center.add(UNNotificationRequest(identifier: tag.isEmpty ? id : tag, content: content, trigger: nil))
        }
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .list, .sound])  // affichée même quand Jarvis est au premier plan
    }

    /// Clic sur une notification : la fenêtre revient et la page suit le lien (`onclick` de la notification).
    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler completionHandler: @escaping () -> Void) {
        let id = response.notification.request.content.userInfo["id"] as? String ?? ""
        DispatchQueue.main.async {
            NSApp.activate(ignoringOtherApps: true)
            self.window.makeKeyAndOrderFront(nil)
            self.webView.evaluateJavaScript("__jarvisNative.clicked('\(id)')")
            completionHandler()
        }
    }
}

let app = NSApplication.shared
let delegate = App()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
