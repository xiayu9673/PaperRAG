// Run the same Studio page in an offscreen, ephemeral macOS WebKit view.
#import <Cocoa/Cocoa.h>
#import <WebKit/WebKit.h>

@interface Probe : NSObject <WKNavigationDelegate, WKDownloadDelegate, WKScriptMessageHandler>
@property(copy) NSString *script;
@property(strong) NSURL *destination;
@end

@implementation Probe
// Only the disposable, offscreen smoke-test view registers this handler.
// Exercise the host viewport, not inline style precedence on a modal dialog.
- (void)userContentController:(WKUserContentController *)controller
      didReceiveScriptMessage:(WKScriptMessage *)message {
    if (!message.frameInfo.isMainFrame || ![message.body isKindOfClass:NSNumber.class]) return;
    const NSInteger width = [message.body integerValue];
    if (width != 446 && width != 940) return;
    [message.webView setFrameSize:NSMakeSize(width, 820)];
    [message.webView layoutSubtreeIfNeeded];
    // An unattached view may otherwise leave a top-layer dialog with no
    // rendering update until the next navigation. No window or file is created.
    [message.webView takeSnapshotWithConfiguration:nil completionHandler:^(NSImage *image, NSError *error) {
        if (error) NSLog(@"Offscreen update: %@", error.localizedDescription);
    }];
}

- (void)webView:(WKWebView *)web decidePolicyForNavigationAction:(WKNavigationAction *)action
      decisionHandler:(void (^)(WKNavigationActionPolicy))decide {
    decide(action.shouldPerformDownload ? WKNavigationActionPolicyDownload : WKNavigationActionPolicyAllow);
}
- (void)webView:(WKWebView *)web navigationAction:(WKNavigationAction *)action didBecomeDownload:(WKDownload *)download {
    download.delegate = self;
}
- (void)download:(WKDownload *)download decideDestinationUsingResponse:(NSURLResponse *)response
 suggestedFilename:(NSString *)name completionHandler:(void (^)(NSURL *))finish {
    finish(self.destination);
}
- (void)downloadDidFinish:(WKDownload *)download {
    puts("PASS: manual coding in WKWebView");
    exit(0);
}
- (void)download:(WKDownload *)download didFailWithError:(NSError *)error resumeData:(NSData *)resumeData {
    NSLog(@"WebKit download failed: %@", error.localizedDescription);
    exit(1);
}
- (void)webView:(WKWebView *)web didFinishNavigation:(WKNavigation *)navigation {
    [web callAsyncJavaScript:self.script arguments:@{} inFrame:nil
              inContentWorld:WKContentWorld.pageWorld
           completionHandler:^(id value, NSError *error) {
        if (error || ![value isEqual:@"passed"]) {
            NSLog(@"Coding smoke check failed: %@ %@", error, value);
            exit(1);
        }
        // Wait for the actual WebKit download delegate to finish writing.
    }];
}
@end

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc != 4) return 2;
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyProhibited];
        WKWebViewConfiguration *cfg = [[WKWebViewConfiguration alloc] init];
        cfg.websiteDataStore = WKWebsiteDataStore.nonPersistentDataStore;
        // This probe never joins a window. Keep its event loop running through
        // the full interaction and download without bringing an app to the front.
        if (@available(macOS 14.0, *)) {
            cfg.preferences.inactiveSchedulingPolicy = WKInactiveSchedulingPolicyNone;
        }
        __attribute__((objc_precise_lifetime)) Probe *probe = [Probe new];
        [cfg.userContentController addScriptMessageHandler:probe name:@"paperViewport"];
        WKWebView *view = [[WKWebView alloc] initWithFrame:NSMakeRect(0, 0, 940, 820) configuration:cfg];
        probe.script = [NSString stringWithUTF8String:argv[2]];
        probe.destination = [NSURL fileURLWithPath:[NSString stringWithUTF8String:argv[3]]];
        view.navigationDelegate = probe;
        NSURL *url = [NSURL URLWithString:[NSString stringWithUTF8String:argv[1]]];
        [view loadRequest:[NSURLRequest requestWithURL:url]];
        [NSApp run];
    }
    return 3;
}
