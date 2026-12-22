// Native macOS window for the loopback Studio. The launch agent owns the server.
#import <Cocoa/Cocoa.h>
#import <WebKit/WebKit.h>

// A preview may load its original archive once. It has no UI or download delegate.
@interface SnapshotView : WKWebView
@property(nonatomic, copy) NSURL *archiveURL;
@property(nonatomic) BOOL started;
@end
@implementation SnapshotView
@end

@interface StudioDesktop : NSObject <NSApplicationDelegate, NSWindowDelegate,
                                     WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate>
@property(nonatomic, strong) NSWindow *window;
@property(nonatomic, strong) NSMutableSet<NSWindow *> *previewWindows;
@property(nonatomic, strong) WKWebView *web;
@property(nonatomic, strong) NSURL *home;
@property(nonatomic, strong) NSTask *startup;
@property(nonatomic) BOOL retryOnReopen;
@property(nonatomic) BOOL recoveryPending;
@property(nonatomic) BOOL reloading;
@property(nonatomic) BOOL enteredInitialFullScreen;
@property(nonatomic, copy) NSString *delayedRecovery;
@end

@implementation StudioDesktop

- (NSString *)appName {
    return [NSBundle.mainBundle objectForInfoDictionaryKey:@"CFBundleDisplayName"];
}

- (NSMenu *)addMenu:(NSString *)title {
    NSMenuItem *item = [NSApp.mainMenu addItemWithTitle:title action:nil keyEquivalent:@""];
    item.submenu = [[NSMenu alloc] initWithTitle:title];
    return item.submenu;
}

- (void)installMenus {
    NSApp.mainMenu = [NSMenu new];
    NSMenu *app = [self addMenu:self.appName];
    [app addItemWithTitle:@"关于个人rag知识库" action:@selector(orderFrontStandardAboutPanel:) keyEquivalent:@""];
    [app addItem:NSMenuItem.separatorItem];
    [app addItemWithTitle:@"隐藏个人rag知识库" action:@selector(hide:) keyEquivalent:@"h"];
    [app addItemWithTitle:@"退出个人rag知识库" action:@selector(terminate:) keyEquivalent:@"q"];
    NSMenu *file = [self addMenu:@"文件"];
    [file addItemWithTitle:@"显示工作台" action:@selector(showStudio:) keyEquivalent:@"n"].target = self;
    [file addItemWithTitle:@"重新载入" action:@selector(reloadPage:) keyEquivalent:@"r"].target = self;
    [file addItemWithTitle:@"关闭窗口" action:@selector(performClose:) keyEquivalent:@"w"];
    NSMenu *edit = [self addMenu:@"编辑"];
    [edit addItemWithTitle:@"撤销" action:@selector(undo:) keyEquivalent:@"z"];
    [edit addItemWithTitle:@"重做" action:@selector(redo:) keyEquivalent:@"Z"];
    [edit addItem:NSMenuItem.separatorItem];
    [edit addItemWithTitle:@"剪切" action:@selector(cut:) keyEquivalent:@"x"];
    [edit addItemWithTitle:@"复制" action:@selector(copy:) keyEquivalent:@"c"];
    [edit addItemWithTitle:@"粘贴" action:@selector(paste:) keyEquivalent:@"v"];
    [edit addItemWithTitle:@"全选" action:@selector(selectAll:) keyEquivalent:@"a"];
    NSMenu *window = [self addMenu:@"窗口"];
    [window addItemWithTitle:@"最小化" action:@selector(performMiniaturize:) keyEquivalent:@"m"];
    [window addItemWithTitle:@"缩放" action:@selector(performZoom:) keyEquivalent:@""];
    NSMenuItem *fsItem = [window addItemWithTitle:@"进入全屏" action:@selector(toggleFullScreen:) keyEquivalent:@"f"];
    fsItem.keyEquivalentModifierMask = NSEventModifierFlagControl | NSEventModifierFlagCommand;
    NSApp.windowsMenu = window;
}

- (NSWindow *)newWindow:(NSString *)title {
    NSRect screen = NSScreen.mainScreen.visibleFrame;
    NSRect rect = NSMakeRect(0, 0, MIN(1360, screen.size.width), MIN(880, screen.size.height - 38));
    NSWindow *win = [[NSWindow alloc] initWithContentRect:rect
        styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable |
                  NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskResizable
        backing:NSBackingStoreBuffered defer:NO];
    // ARC owns every window. AppKit's extra release on close would over-release it.
    win.releasedWhenClosed = NO;
    win.delegate = self;
    win.title = title;
    win.minSize = NSMakeSize(800, 560);
    win.collectionBehavior |= NSWindowCollectionBehaviorFullScreenPrimary;
    [win center];
    return win;
}

- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    [self installMenus];
    NSNumber *port = [NSBundle.mainBundle objectForInfoDictionaryKey:@"PaperRAGPort"];
    if (![port isKindOfClass:NSNumber.class] || port.integerValue < 1 || port.integerValue > 65535) port = @8765;
    self.home = [NSURL URLWithString:[NSString stringWithFormat:@"http://127.0.0.1:%@/", port]];
    self.previewWindows = [NSMutableSet set];
    self.window = [self newWindow:self.appName];
    WKWebViewConfiguration *configuration = [WKWebViewConfiguration new];
    [configuration.userContentController addUserScript:[[WKUserScript alloc]
        initWithSource:@"window.paperRagNativeDownloads=true"
        injectionTime:WKUserScriptInjectionTimeAtDocumentStart forMainFrameOnly:YES]];
    self.web = [[WKWebView alloc] initWithFrame:self.window.contentView.bounds configuration:configuration];
    self.web.navigationDelegate = self;
    self.web.UIDelegate = self;
    self.window.contentView = self.web;
    [self showStudio:nil];
    [self reloadStudio:nil];
    dispatch_async(dispatch_get_main_queue(), ^{
        if (!self.enteredInitialFullScreen &&
            self.window.visible &&
            self.window.canBecomeKeyWindow &&
            !(self.window.styleMask & NSWindowStyleMaskFullScreen)) {
            self.enteredInitialFullScreen = YES;
            [self.window toggleFullScreen:nil];
        }
    });
}

- (void)showStudio:(id)sender {
    if (self.window.miniaturized) [self.window deminiaturize:nil];
    [self.window makeKeyAndOrderFront:nil];
    [self.window makeFirstResponder:self.web];
    if (self.retryOnReopen) [self reloadStudio:nil];
}

- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication *)app {
    return NO;
}

- (BOOL)applicationShouldHandleReopen:(NSApplication *)app hasVisibleWindows:(BOOL)visible {
    [self showStudio:nil];
    return NO;
}

- (void)windowWillClose:(NSNotification *)note {
    if (note.object == self.window) {
        // Keep the live document for reopening with the Dock or Command-N.
        [self.web pauseAllMediaPlaybackWithCompletionHandler:nil];
    } else {
        SnapshotView *snapshot = (SnapshotView *)[note.object contentView];
        snapshot.navigationDelegate = nil;
        [snapshot stopLoading];
        [snapshot pauseAllMediaPlaybackWithCompletionHandler:nil];
        [self.previewWindows removeObject:note.object];
    }
}

- (void)applicationWillTerminate:(NSNotification *)notification {
    NSTask *task = self.startup;
    self.startup = nil;
    if (task.running) [task terminate];
}

- (NSString *)configurationPath {
    return [NSBundle.mainBundle objectForInfoDictionaryKey:@"PaperRAGConfigPath"];
}

- (void)reloadPage:(id)sender {
    if (self.startup || self.reloading || self.window.attachedSheet || self.recoveryPending) return;
    if (self.retryOnReopen || !self.web.URL) { [self reloadStudio:nil]; return; }
    self.reloading = YES;
    // Keep the launcher's identity check even when no new process is needed.
    [self.web callAsyncJavaScript:
        @"const r=await fetch('/api/health',{cache:'no-store',redirect:'error',signal:AbortSignal.timeout?.(4000)});"
         "const h=await r.json();return r.ok&&h.ok===true&&h.app==='Paper RAG Studio'?h.config_path:null;"
        arguments:@{} inFrame:nil inContentWorld:WKContentWorld.pageWorld completionHandler:^(id path,NSError *error) {
            self.reloading = NO;
            if (error) { [self loadingFailed]; return; }
            if (![path isKindOfClass:NSString.class] || ![path isAbsolutePath] ||
                ![[path stringByResolvingSymlinksInPath] isEqual:self.configurationPath.stringByResolvingSymlinksInPath]) {
                [self loadingFailedWithMessage:@"无法确认后台使用的知识库，请关闭其他安装目录的后台再重新连接。"];
                return;
            }
            [self.web evaluateJavaScript:@"window.prepareStudioReload?.()" completionHandler:^(id result,NSError *failure) {
                if (!failure && ![result isEqual:@NO]) [self.web reloadFromOrigin];
            }];
        }];
}

- (void)reloadStudio:(id)sender {
    // The sheet can still be attached during its retry callback.
    if (self.startup || self.recoveryPending) return;
    self.retryOnReopen = NO;
    self.window.title = @"正在连接本机工作台…";
    NSTask *task = [NSTask new];
    task.executableURL = [NSBundle.mainBundle.executableURL.URLByDeletingLastPathComponent
                          URLByAppendingPathComponent:@"PaperRAGStudio"];
    task.arguments = @[@"--ensure-backend"];
    task.terminationHandler = ^(NSTask *finished) {
        dispatch_async(dispatch_get_main_queue(), ^{
            if (self.startup != finished) return;
            self.startup = nil;
            if (finished.terminationReason == NSTaskTerminationReasonExit && finished.terminationStatus == 0) {
                [self.web loadRequest:[NSURLRequest requestWithURL:self.home]];
            } else if (finished.terminationReason == NSTaskTerminationReasonExit && finished.terminationStatus == 2) {
                [self loadingFailedWithMessage:@"无法确认当前后台连接的是这份知识库。请先关闭其他安装目录的后台，再重新连接。"];
            } else {
                [self loadingFailed];
            }
        });
    };
    self.startup = task;
    if (![task launchAndReturnError:nil]) {
        self.startup = nil;
        [self loadingFailed];
    }
}

- (void)loadingFailed {
    [self loadingFailedWithMessage:@"请重新连接。若仍未打开，请检查安装目录是否已移动。"];
}

- (void)loadingFailedWithMessage:(NSString *)message {
    self.retryOnReopen = YES;
    self.window.title = self.appName;
    // AppKit can queue the alert behind a file dialog. Never attach it to a closed window.
    if (!self.window.visible || self.recoveryPending) return;
    if (self.window.attachedSheet) {
        self.delayedRecovery = message;
        return;
    }
    self.recoveryPending = YES;
    NSAlert *alert = [NSAlert new];
    alert.messageText = @"工作台暂时无法打开";
    alert.informativeText = message;
    [alert addButtonWithTitle:@"重新连接"];
    [alert addButtonWithTitle:@"关闭窗口"];
    [alert beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse answer) {
        self.recoveryPending = NO;
        if (answer == NSAlertFirstButtonReturn) [self reloadStudio:nil];
        else [self.window close];
    }];
}

- (void)windowDidEndSheet:(NSNotification *)notification {
    if (notification.object != self.window || !self.delayedRecovery) return;
    dispatch_async(dispatch_get_main_queue(), ^{
        NSString *message = self.delayedRecovery;
        self.delayedRecovery = nil;
        if (message && self.retryOnReopen) [self loadingFailedWithMessage:message];
    });
}

- (void)webView:(WKWebView *)web didFinishNavigation:(WKNavigation *)navigation {
    if (web == self.web) {
        self.retryOnReopen = NO;
        self.window.title = self.appName;
    }
}

- (void)webView:(WKWebView *)web didFailProvisionalNavigation:(WKNavigation *)nav withError:(NSError *)err {
    if (web == self.web && err.code != NSURLErrorCancelled) [self loadingFailed];
}

- (void)webView:(WKWebView *)web didFailNavigation:(WKNavigation *)nav withError:(NSError *)err {
    [self webView:web didFailProvisionalNavigation:nav withError:err];
}

- (void)webViewWebContentProcessDidTerminate:(WKWebView *)web {
    if (web == self.web) [self loadingFailed];
}

- (void)webView:(WKWebView *)web decidePolicyForNavigationAction:(WKNavigationAction *)action
    decisionHandler:(void (^)(WKNavigationActionPolicy))reply {
    NSURL *url = action.request.URL;
    BOOL local = [url.scheme isEqual:self.home.scheme] && [url.host isEqual:self.home.host]
        && [url.port isEqual:self.home.port];
    if (web != self.web) {
        SnapshotView *snapshot = [web isKindOfClass:SnapshotView.class] ? (SnapshotView *)web : nil;
        BOOL allowed = snapshot && !snapshot.started && local && [url isEqual:snapshot.archiveURL]
            && [url.path isEqual:@"/api/file/snapshot"] && !action.shouldPerformDownload
            && action.targetFrame.mainFrame && action.navigationType == WKNavigationTypeOther
            && [action.request.HTTPMethod isEqual:@"GET"];
        snapshot.started = YES;
        reply(allowed ? WKNavigationActionPolicyAllow : WKNavigationActionPolicyCancel);
        return;
    }
    if (action.shouldPerformDownload && (local || [url.scheme isEqual:@"blob"])) {
        reply(WKNavigationActionPolicyDownload);
    } else if (local && action.targetFrame) {
        reply(WKNavigationActionPolicyAllow);
    } else if (local && [url.path isEqual:@"/api/file/snapshot"] &&
               [action.request.HTTPMethod isEqual:@"GET"]) {
        reply(WKNavigationActionPolicyCancel);
        NSWindow *preview = [self newWindow:@"采集时的页面"];
        [self.previewWindows addObject:preview];
        WKWebViewConfiguration *config = [WKWebViewConfiguration new];
        config.websiteDataStore = WKWebsiteDataStore.nonPersistentDataStore;
        config.defaultWebpagePreferences.allowsContentJavaScript = NO;
        SnapshotView *snapshot = [[SnapshotView alloc] initWithFrame:preview.contentView.bounds configuration:config];
        snapshot.archiveURL = url;
        snapshot.navigationDelegate = self;
        preview.contentView = snapshot;
        [preview makeKeyAndOrderFront:nil];
        [snapshot loadRequest:action.request];
    } else {
        reply(WKNavigationActionPolicyCancel);
        if (action.navigationType == WKNavigationTypeLinkActivated &&
            ([url.scheme isEqual:@"https"] || [url.scheme isEqual:@"http"]))
            [NSWorkspace.sharedWorkspace openURL:url];
    }
}

- (void)webView:(WKWebView *)web decidePolicyForNavigationResponse:(WKNavigationResponse *)response
    decisionHandler:(void (^)(WKNavigationResponsePolicy))reply {
    BOOL archive = [web isKindOfClass:SnapshotView.class] && response.forMainFrame &&
        [response.response.URL isEqual:((SnapshotView *)web).archiveURL] &&
        [response.response.MIMEType isEqual:@"text/html"] && response.canShowMIMEType;
    reply(web == self.web || archive ? WKNavigationResponsePolicyAllow : WKNavigationResponsePolicyCancel);
}

- (void)webView:(WKWebView *)web runOpenPanelWithParameters:(WKOpenPanelParameters *)parameters
    initiatedByFrame:(WKFrameInfo *)frame completionHandler:(void (^)(NSArray<NSURL *> *))reply {
    if (web != self.web || !self.window.visible || self.window.attachedSheet) {
        reply(nil);
        return;
    }
    NSOpenPanel *panel = [NSOpenPanel openPanel];
    panel.canChooseDirectories = parameters.allowsDirectories;
    panel.canChooseFiles = !parameters.allowsDirectories;
    panel.allowsMultipleSelection = parameters.allowsMultipleSelection;
    [panel beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse answer) {
        reply(answer == NSModalResponseOK ? panel.URLs : nil);
    }];
}

- (void)webView:(WKWebView *)web navigationAction:(WKNavigationAction *)action didBecomeDownload:(WKDownload *)download {
    if (web != self.web) { [download cancel:nil]; return; }
    download.delegate = self;
}

- (void)releaseDownload:(WKDownload *)download {
    NSURL *url = download.originalRequest.URL;
    if (![url.scheme isEqual:@"blob"]) return;
    [self.web callAsyncJavaScript:@"URL.revokeObjectURL(url)" arguments:@{@"url":url.absoluteString}
                         inFrame:nil inContentWorld:WKContentWorld.pageWorld completionHandler:nil];
}

- (void)downloadDidFinish:(WKDownload *)download {
    [self releaseDownload:download];
}

- (void)download:(WKDownload *)download decideDestinationUsingResponse:(NSURLResponse *)response
    suggestedFilename:(NSString *)name completionHandler:(void (^)(NSURL *))reply {
    if (!self.window.visible || self.window.attachedSheet) {
        if ([download isKindOfClass:WKDownload.class]) [self releaseDownload:download];
        reply(nil);
        return;
    }
    NSSavePanel *panel = [NSSavePanel savePanel];
    panel.nameFieldStringValue = name.lastPathComponent;
    [panel beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse answer) {
        reply(answer == NSModalResponseOK ? panel.URL : nil);
        if (answer != NSModalResponseOK) [self releaseDownload:download];
    }];
}

- (void)download:(WKDownload *)download didFailWithError:(NSError *)error resumeData:(NSData *)data {
    [self releaseDownload:download];
    if (error.code == NSURLErrorCancelled || !self.window.visible || self.window.attachedSheet) return;
    NSAlert *alert = [NSAlert new];
    alert.messageText = @"文件未能保存";
    alert.informativeText = @"请检查剩余空间，换一个文件名或保存位置后重新下载。";
    [alert beginSheetModalForWindow:self.window completionHandler:nil];
}
@end

int main(void) {
    @autoreleasepool {
        NSApplication *app = NSApplication.sharedApplication;
        StudioDesktop *delegate __attribute__((objc_precise_lifetime)) = [StudioDesktop new];
        app.delegate = delegate;
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        [app run];
    }
    return 0;
}
