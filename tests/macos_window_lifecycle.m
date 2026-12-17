#import <Cocoa/Cocoa.h>
#import <WebKit/WebKit.h>

static void check(BOOL passed, NSString *message) {
    if (!passed) {
        fprintf(stderr, "%s\n", message.UTF8String);
        exit(1);
    }
}

// Keep real AppKit objects and close notifications, but never order a window
// on the user's desktop. An alert sheet has its own opacity and animation.
@interface SilentWindow : NSWindow
@property(nonatomic) BOOL presented;
@property(nonatomic, strong) NSWindow *pendingSheet;
@property(nonatomic, copy) void (^reply)(NSModalResponse);
@end

@implementation SilentWindow
- (void)makeKeyAndOrderFront:(id)sender { self.presented = YES; }
- (BOOL)isVisible { return self.presented; }
- (BOOL)canBecomeKeyWindow { return NO; }
- (BOOL)canBecomeMainWindow { return NO; }
- (void)orderWindow:(NSWindowOrderingMode)place relativeTo:(NSInteger)other {
    check(place == NSWindowOut, @"Test tried to display a system window");
    [super orderWindow:place relativeTo:other];
}
- (void)close {
    self.presented = NO;
    [super close];
}
- (NSWindow *)attachedSheet { return self.pendingSheet; }
- (NSArray<NSWindow *> *)sheets { return self.pendingSheet ? @[self.pendingSheet] : @[]; }
- (void)beginSheet:(NSWindow *)sheet completionHandler:(void (^)(NSModalResponse))handler {
    check(!self.pendingSheet && !sheet.visible, @"Nested or visible sheet");
    self.pendingSheet = sheet;
    self.reply = handler;
}
- (void)endSheet:(NSWindow *)sheet { [self endSheet:sheet returnCode:NSModalResponseStop]; }
- (void)endSheet:(NSWindow *)sheet returnCode:(NSModalResponse)answer {
    check(sheet && sheet == self.pendingSheet, @"Unexpected sheet dismissal");
    void (^handler)(NSModalResponse) = self.reply;
    self.reply = nil;
    self.pendingSheet = nil;
    if (handler) handler(answer);
    [NSNotificationCenter.defaultCenter postNotificationName:NSWindowDidEndSheetNotification object:self];
}
@end

@interface SilentAlert : NSAlert
@end
@implementation SilentAlert
- (void)beginSheetModalForWindow:(NSWindow *)window completionHandler:(void (^)(NSModalResponse))handler {
    check([window isKindOfClass:SilentWindow.class], @"Unexpected alert parent");
    check(handler && [self.messageText isEqual:@"工作台暂时无法打开"] && self.informativeText.length &&
          self.buttons.count == 2 && [self.buttons[0].title isEqual:@"重新连接"] &&
          [self.buttons[1].title isEqual:@"关闭窗口"], @"Missing recovery prompt or actions");
    [window beginSheet:self.window completionHandler:handler];
}
@end

// Substitute presentation only inside this test executable. The application
// target compiles PaperRAGDesktop.m directly, with the original Cocoa classes.
#define NSWindow SilentWindow
#define NSAlert SilentAlert
#define main studio_main
#import "../scripts/PaperRAGDesktop.m"
#undef main
#undef NSAlert
#undef NSWindow

@interface TestDesktop : StudioDesktop
@property(nonatomic, strong) NSURL *fixture;
@property(nonatomic, copy) NSString *failureMessage;
@property(nonatomic) NSInteger blocked;
@property(nonatomic) NSInteger loads;
@end

@implementation TestDesktop
- (void)loadingFailedWithMessage:(NSString *)message {
    self.failureMessage = message;
    [super loadingFailedWithMessage:message];
}
- (NSString *)appName { return @"Window test"; }
- (NSString *)configurationPath { return @"/fixture/config.toml"; }
- (void)webView:(WKWebView *)web didFinishNavigation:(WKNavigation *)navigation {
    if (web == self.web) self.loads++;
    [super webView:web didFinishNavigation:navigation];
}
- (void)webView:(WKWebView *)web decidePolicyForNavigationAction:(WKNavigationAction *)action
    decisionHandler:(void (^)(WKNavigationActionPolicy))reply {
    [super webView:web decidePolicyForNavigationAction:action decisionHandler:^(WKNavigationActionPolicy decision) {
        if (web != self.web && decision == WKNavigationActionPolicyCancel) self.blocked++;
        reply(decision);
    }];
}
- (NSURL *)home { return self.fixture; }
@end

static BOOL waitFor(BOOL (^condition)(void)) {
    NSDate *limit = [NSDate dateWithTimeIntervalSinceNow:5];
    while (limit.timeIntervalSinceNow > 0) {
        @autoreleasepool {
            if (condition()) return YES;
            [NSRunLoop.mainRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.02]];
        }
    }
    return NO;
}

static void openPreview(TestDesktop *desktop) {
    NSUInteger count = desktop.previewWindows.count;
    [desktop.web evaluateJavaScript:@"document.querySelector('a').click()" completionHandler:nil];
    check(waitFor(^BOOL{
        if (desktop.previewWindows.count != count + 1) return NO;
        for (NSWindow *window in desktop.previewWindows) {
            WKWebView *web = (WKWebView *)window.contentView;
            if (!window.visible || ![web.title isEqual:@"Snapshot"]) return NO;
            check(!window.releasedWhenClosed, @"AppKit must not release ARC-owned windows");
        }
        return YES;
    }), @"Preview did not open");
}

static void checkRecovery(TestDesktop *desktop, NSString *helper) {
    NSString *marker = [helper stringByAppendingString:@".fail"];
    NSFileManager *files = NSFileManager.defaultManager;
    check([files createFileAtPath:marker contents:nil attributes:nil], @"Cannot arm failure");
    [desktop reloadStudio:nil];
    NSTask *attempt = desktop.startup;
    [desktop reloadStudio:nil];
    check(attempt && desktop.startup == attempt, @"Duplicate startup task");
    check(waitFor(^BOOL{ return desktop.retryOnReopen && desktop.window.attachedSheet; }),
          @"Failed launcher did not offer recovery");
    check([files removeItemAtPath:marker error:nil], @"Cannot reset helper");
    [desktop.window endSheet:desktop.window.attachedSheet returnCode:NSAlertFirstButtonReturn];
    check(waitFor(^BOOL{
        return !desktop.retryOnReopen && !desktop.startup && !desktop.web.loading
               && !desktop.window.attachedSheet && [desktop.window.title isEqual:desktop.appName];
    }), @"Retry did not restore the workbench");

    NSString *wrong = [helper stringByAppendingString:@".wrong"];
    check([files createFileAtPath:wrong contents:nil attributes:nil], @"Cannot arm mismatch");
    [desktop reloadStudio:nil];
    check(waitFor(^BOOL{ return desktop.retryOnReopen && desktop.window.attachedSheet; }) &&
          [desktop.failureMessage containsString:@"知识库"], @"Wrong backend was not identified");
    check([files removeItemAtPath:wrong error:nil], @"Cannot reset mismatch");
    [desktop.window endSheet:desktop.window.attachedSheet returnCode:NSAlertFirstButtonReturn];
    check(waitFor(^BOOL{ return !desktop.startup && !desktop.web.loading &&
          !desktop.retryOnReopen && !desktop.window.attachedSheet; }), @"Mismatch recovery failed");

    [desktop webViewWebContentProcessDidTerminate:desktop.web];
    [desktop webViewWebContentProcessDidTerminate:desktop.web];
    check(desktop.window.sheets.count == 1, @"Duplicate recovery sheets");
    [desktop.window endSheet:desktop.window.attachedSheet returnCode:NSAlertSecondButtonReturn];
    check(waitFor(^BOOL{ return !desktop.window.visible && !desktop.recoveryPending; }),
          @"Closing the alert did not leave Studio available for reopening");
    [desktop webViewWebContentProcessDidTerminate:desktop.web];
    check(!desktop.window.attachedSheet && desktop.retryOnReopen, @"Hidden recovery sheet");
    __block int replies = 0;
    // Hidden-window cancellation must complete without consulting WebKit's request objects.
    id unused = NSNull.null;
    [desktop webView:desktop.web runOpenPanelWithParameters:unused initiatedByFrame:unused
        completionHandler:^(NSArray<NSURL *> *urls) {
            check(!urls, @"Unexpected upload"); replies++;
        }];
    [desktop download:unused decideDestinationUsingResponse:unused suggestedFilename:@"fixture.txt"
        completionHandler:^(NSURL *url) {
            check(!url, @"Unexpected download"); replies++;
        }];
    check(replies == 2 && !desktop.window.attachedSheet, @"Hidden panel or missing callback");
    [desktop showStudio:nil];
    check(desktop.startup != nil, @"Command-N did not retry");
    check(waitFor(^BOOL{
        return !desktop.startup && !desktop.web.loading && !desktop.retryOnReopen
               && [desktop.window.title isEqual:desktop.appName] && desktop.window.visible;
    }), @"Reopening failed");
}

int main(int argc, const char **argv) {
    @autoreleasepool {
        NSApplication *app = NSApplication.sharedApplication;
        [app setActivationPolicy:NSApplicationActivationPolicyProhibited];
        check(app.activationPolicy == NSApplicationActivationPolicyProhibited && !app.active,
              @"Window tests must run in the background");
        for (NSNotificationName name in @[NSApplicationDidBecomeActiveNotification,
                NSWindowDidBecomeKeyNotification, NSWindowDidBecomeMainNotification,
                NSWindowWillBeginSheetNotification]) {
            [NSNotificationCenter.defaultCenter addObserverForName:name object:nil queue:nil
                usingBlock:^(NSNotification *note) { check(NO, note.name); }];
        }
        TestDesktop *desktop = [TestDesktop new];
        desktop.fixture = [NSURL URLWithString:@(argv[1])];
        [NSApp finishLaunching];
        [desktop applicationDidFinishLaunching:
            [NSNotification notificationWithName:NSApplicationDidFinishLaunchingNotification object:NSApp]];
        check(waitFor(^BOOL{ return desktop.web.URL && !desktop.web.loading; }), @"Startup failed");
        checkRecovery(desktop, @(argv[2]));
        NSInteger count = desktop.loads;
        [desktop reloadPage:nil];
        check(!desktop.startup && waitFor(^BOOL{ return desktop.loads > count; }), @"Page reload restarted the backend or failed");
        NSWindow *sheet = [desktop newWindow:@"Test sheet"];
        [desktop.window beginSheet:sheet completionHandler:nil];
        __block int declined = 0;
        [desktop webView:desktop.web runOpenPanelWithParameters:(id)NSNull.null initiatedByFrame:(id)NSNull.null
            completionHandler:^(NSArray<NSURL *> *urls) { if (!urls) declined++; }];
        [desktop download:(id)NSNull.null decideDestinationUsingResponse:(id)NSNull.null suggestedFilename:@"example"
            completionHandler:^(NSURL *url) { if (!url) declined++; }];
        check(declined == 2 && desktop.window.sheets.count == 1, @"Nested panels");
        [desktop webViewWebContentProcessDidTerminate:desktop.web];
        check(desktop.delayedRecovery && desktop.window.attachedSheet == sheet,
              @"Recovery did not wait for the existing dialog");
        [desktop.window endSheet:sheet];
        check(waitFor(^BOOL{ return desktop.recoveryPending && desktop.window.attachedSheet; }),
              @"Missing delayed recovery");
        NSInteger priorLoads = desktop.loads;
        [desktop.window endSheet:desktop.window.attachedSheet returnCode:NSAlertFirstButtonReturn];
        check(waitFor(^BOOL{ return desktop.loads > priorLoads && !desktop.recoveryPending &&
                                    !desktop.window.attachedSheet; }), @"Delayed retry did not finish");
        WKWebView *original = desktop.web;
        for (int round = 0; round < 3; round++) {
            openPreview(desktop);
            @autoreleasepool {
                WKWebView *preview = (WKWebView *)desktop.previewWindows.anyObject.contentView;
                for (NSString *path in @[@"/", @"/api/health", @"/api/file/snapshot", @"/api/file/snapshot?download=1"]) {
                    NSInteger before = desktop.blocked;
                    [preview loadRequest:[NSURLRequest requestWithURL:[NSURL URLWithString:path relativeToURL:desktop.fixture]]];
                    check(waitFor(^BOOL{ return desktop.blocked > before; }), @"Preview escaped the archive");
                    check(!desktop.window.attachedSheet && desktop.previewWindows.count == 1, @"Unexpected UI");
                }
            }
            openPreview(desktop);
            for (NSUInteger remaining = 2; remaining > 0;) {
                remaining--;
                __weak NSWindow *closed;
                @autoreleasepool {
                    closed = desktop.previewWindows.anyObject;
                    if (remaining) [[closed standardWindowButton:NSWindowCloseButton] performClick:nil];
                    else [closed performClose:nil];
                }
                check(desktop.previewWindows.count == remaining, @"Wrong preview removed");
                check(waitFor(^BOOL{ return !closed; }), @"Closed preview leaked");
                check(desktop.window.visible, @"Preview closed the main window");
            }
            [desktop.window performClose:nil];
            check(!desktop.window.visible, @"Main window did not close");
            [desktop applicationShouldHandleReopen:NSApp hasVisibleWindows:NO];
            check(desktop.window.visible && desktop.window.contentView == original,
                  @"Reopening lost the live document");
        }
        NSTask *helper = [NSTask new];
        helper.executableURL = [NSURL fileURLWithPath:@"/bin/sleep"];
        helper.arguments = @[@"20"];
        check([helper launchAndReturnError:nil], @"Cannot start fixture");
        desktop.startup = helper;
        [desktop applicationWillTerminate:[NSNotification notificationWithName:NSApplicationWillTerminateNotification object:NSApp]];
        check(!desktop.startup && waitFor(^BOOL{ return !helper.running; }), @"Startup helper survived quit");
        NSString *finished = [@(argv[2]).stringByDeletingLastPathComponent
            stringByAppendingPathComponent:@"completed"];
        check([NSFileManager.defaultManager createFileAtPath:finished contents:nil attributes:nil],
              @"Missing completion marker");
    }
    return 0;
}
