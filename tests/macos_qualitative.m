// Run the same Studio page in an offscreen, ephemeral macOS WebKit view.
#import <Cocoa/Cocoa.h>
#import <WebKit/WebKit.h>

@interface Probe : NSObject <WKNavigationDelegate>
@property(copy) NSString *script;
@end

@implementation Probe
- (void)webView:(WKWebView *)web didFinishNavigation:(WKNavigation *)navigation {
    [web callAsyncJavaScript:self.script arguments:@{} inFrame:nil
              inContentWorld:WKContentWorld.pageWorld
           completionHandler:^(id value, NSError *error) {
        if (error || ![value isEqual:@"passed"]) {
            NSLog(@"Coding smoke check failed: %@ %@", error, value);
            exit(1);
        }
        puts("PASS: manual coding in WKWebView");
        exit(0);
    }];
}
@end

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc != 3) return 2;
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyProhibited];
        WKWebViewConfiguration *cfg = [[WKWebViewConfiguration alloc] init];
        cfg.websiteDataStore = WKWebsiteDataStore.nonPersistentDataStore;
        WKWebView *view = [[WKWebView alloc] initWithFrame:NSMakeRect(0, 0, 940, 820) configuration:cfg];
        __attribute__((objc_precise_lifetime)) Probe *probe = [Probe new];
        probe.script = [NSString stringWithUTF8String:argv[2]];
        view.navigationDelegate = probe;
        NSURL *url = [NSURL URLWithString:[NSString stringWithUTF8String:argv[1]]];
        [view loadRequest:[NSURLRequest requestWithURL:url]];
        [NSApp run];
    }
    return 3;
}
