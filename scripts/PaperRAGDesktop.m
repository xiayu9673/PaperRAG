// Native macOS window for the loopback Studio. The launch agent owns the server.
#import <Cocoa/Cocoa.h>
#import <WebKit/WebKit.h>

@interface StudioDesktop : NSObject <NSApplicationDelegate, NSWindowDelegate,
                                     WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate>
@property(nonatomic, strong) NSWindow *window;
@property(nonatomic, strong) WKWebView *web;
@property(nonatomic, strong) NSURL *home;
@property(nonatomic, strong) NSTask *startup;
@property(nonatomic) BOOL retryOnReopen;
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
    [file addItemWithTitle:@"重新载入" action:@selector(reloadStudio:) keyEquivalent:@"r"].target = self;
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
    NSApp.windowsMenu = window;
}

- (NSWindow *)newWindow:(NSString *)title {
    NSRect screen = NSScreen.mainScreen.visibleFrame;
    NSRect rect = NSMakeRect(0, 0, MIN(1360, screen.size.width), MIN(880, screen.size.height - 38));
    NSWindow *win = [[NSWindow alloc] initWithContentRect:rect
        styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable |
                  NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskResizable
        backing:NSBackingStoreBuffered defer:NO];
    win.title = title;
    win.minSize = NSMakeSize(800, 560);
    [win center];
    return win;
}

- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    [self installMenus];
    NSNumber *port = [NSBundle.mainBundle objectForInfoDictionaryKey:@"PaperRAGPort"];
    self.home = [NSURL URLWithString:[NSString stringWithFormat:@"http://127.0.0.1:%@/", port]];
    self.window = [self newWindow:self.appName];
    self.window.delegate = self;
    // Retain both the NSWindow and its live document after Command-W.
    self.window.releasedWhenClosed = NO;
    [self.window setFrameAutosaveName:@"PaperRAGMainWindow"];
    self.web = [[WKWebView alloc] initWithFrame:self.window.contentView.bounds];
    self.web.navigationDelegate = self;
    self.web.UIDelegate = self;
    self.window.contentView = self.web;
    [self showStudio:nil];
    [self reloadStudio:nil];
}

- (void)showStudio:(id)sender {
    if (self.window.miniaturized) [self.window deminiaturize:nil];
    [self.window makeKeyAndOrderFront:nil];
    [self.window makeFirstResponder:self.web];
}

- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication *)app {
    return NO;
}

- (BOOL)applicationShouldHandleReopen:(NSApplication *)app hasVisibleWindows:(BOOL)visible {
    [self showStudio:nil];
    if (self.retryOnReopen) [self reloadStudio:nil];
    return NO;
}

- (void)windowWillClose:(NSNotification *)note {
    [self.web pauseAllMediaPlaybackWithCompletionHandler:nil];
}

- (void)reloadStudio:(id)sender {
    if (self.startup) return;
    self.retryOnReopen = NO;
    self.window.title = @"正在连接本机工作台…";
    NSTask *task = [NSTask new];
    task.executableURL = [NSBundle.mainBundle.executableURL.URLByDeletingLastPathComponent
                          URLByAppendingPathComponent:@"PaperRAGStudio"];
    task.arguments = @[@"--ensure-backend"];
    task.terminationHandler = ^(NSTask *finished) {
        dispatch_async(dispatch_get_main_queue(), ^{
            self.startup = nil;
            if (finished.terminationStatus == 0) {
                [self.web loadRequest:[NSURLRequest requestWithURL:self.home]];
            } else {
                [NSApp terminate:nil];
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
    self.retryOnReopen = YES;
    self.window.title = self.appName;
    if (self.window.attachedSheet) return;
    NSAlert *alert = [NSAlert new];
    alert.messageText = @"工作台暂时无法打开";
    alert.informativeText = @"请重新连接。若仍未打开，请检查安装目录是否已移动。";
    [alert addButtonWithTitle:@"重新连接"];
    [alert addButtonWithTitle:@"关闭窗口"];
    [alert beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse answer) {
        if (answer == NSAlertFirstButtonReturn) [self reloadStudio:nil];
        else [self.window close];
    }];
}

- (void)webView:(WKWebView *)web didFinishNavigation:(WKNavigation *)navigation {
    if (web == self.web) self.window.title = self.appName;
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
    if (action.shouldPerformDownload && (local || [url.scheme isEqual:@"blob"])) {
        reply(WKNavigationActionPolicyDownload);
    } else if (local && action.targetFrame) {
        reply(WKNavigationActionPolicyAllow);
    } else if (local && [url.path isEqual:@"/api/file/snapshot"]) {
        reply(WKNavigationActionPolicyCancel);
        NSWindow *preview = [self newWindow:@"采集时的页面"];
        WKWebViewConfiguration *config = [WKWebViewConfiguration new];
        config.websiteDataStore = WKWebsiteDataStore.nonPersistentDataStore;
        config.defaultWebpagePreferences.allowsContentJavaScript = NO;
        WKWebView *snapshot = [[WKWebView alloc] initWithFrame:preview.contentView.bounds configuration:config];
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

- (void)webView:(WKWebView *)web runOpenPanelWithParameters:(WKOpenPanelParameters *)parameters
    initiatedByFrame:(WKFrameInfo *)frame completionHandler:(void (^)(NSArray<NSURL *> *))reply {
    NSOpenPanel *panel = [NSOpenPanel openPanel];
    panel.canChooseDirectories = parameters.allowsDirectories;
    panel.canChooseFiles = !parameters.allowsDirectories;
    panel.allowsMultipleSelection = parameters.allowsMultipleSelection;
    [panel beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse answer) {
        reply(answer == NSModalResponseOK ? panel.URLs : nil);
    }];
}

- (void)webView:(WKWebView *)web navigationAction:(WKNavigationAction *)action didBecomeDownload:(WKDownload *)download {
    download.delegate = self;
}

- (void)download:(WKDownload *)download decideDestinationUsingResponse:(NSURLResponse *)response
    suggestedFilename:(NSString *)name completionHandler:(void (^)(NSURL *))reply {
    NSSavePanel *panel = [NSSavePanel savePanel];
    panel.nameFieldStringValue = name.lastPathComponent;
    [panel beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse answer) {
        reply(answer == NSModalResponseOK ? panel.URL : nil);
    }];
}

- (void)download:(WKDownload *)download didFailWithError:(NSError *)error resumeData:(NSData *)data {
    if (error.code == NSURLErrorCancelled) return;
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
