#include <libfreenect2/libfreenect2.hpp>
#include <libfreenect2/frame_listener_impl.h>
#include <libfreenect2/logger.h>
#include <turbojpeg.h>

#include <chrono>
#include <cstdio>
#include <cstring>
#include <vector>

int main() {
    constexpr int width = 640, height = 360, pixel_bytes = 4;
    using Clock = std::chrono::steady_clock;
    libfreenect2::setGlobalLogger(nullptr);
    libfreenect2::Freenect2 context;
    libfreenect2::SyncMultiFrameListener listener(libfreenect2::Frame::Color);
    auto *camera = context.openDefaultDevice();
    if (!camera) {
        std::fprintf(stderr, "Could not open Kinect RGB camera\n");
        return 1;
    }
    camera->setColorFrameListener(&listener);
    auto encoder = tjInitCompress();
    if (encoder && camera->startStreams(true, false)) {
        std::vector<unsigned char> scaled(width * height * pixel_bytes);
        libfreenect2::FrameMap frames;
        auto next = Clock::now();
        auto next_snapshot = next;
        while (listener.waitForNewFrame(frames, 3000)) {
            const auto now = Clock::now();
            const auto *color = frames.at(libfreenect2::Frame::Color);
            bool ok = true;
            if (now >= next && color->format == libfreenect2::Frame::BGRX) {
                next = now + std::chrono::milliseconds(190);
                for (int y = 0; y < height; ++y) {
                    for (int x = 0; x < width; ++x) {
                        const auto source = ((y * color->height / height) * color->width
                            + x * color->width / width) * pixel_bytes;
                        std::memcpy(&scaled[(y * width + x) * pixel_bytes], color->data + source, pixel_bytes);
                    }
                }
                unsigned char *jpeg = nullptr;
                unsigned long size = 0;
                ok = tjCompress2(encoder, scaled.data(), width, 0, height, TJPF_BGRX,
                                 &jpeg, &size, TJSAMP_420, 85, 0) == 0;
                if (ok) {
                    ok = std::printf("%lu\n", size) > 0
                        && std::fwrite(jpeg, 1, size, stdout) == size && std::fflush(stdout) == 0;
                }
                tjFree(jpeg);
                if (ok && now >= next_snapshot) {
                    next_snapshot = now + std::chrono::milliseconds(850);
                    jpeg = nullptr;
                    size = 0;
                    ok = tjCompress2(encoder, color->data, color->width, 0, color->height,
                                     TJPF_BGRX, &jpeg, &size, TJSAMP_420, 90, 0) == 0;
                    if (ok) {
                        ok = std::printf("-%lu\n", size) > 0
                            && std::fwrite(jpeg, 1, size, stdout) == size && std::fflush(stdout) == 0;
                    }
                    tjFree(jpeg);
                }
            }
            listener.release(frames);
            if (!ok) break;
        }
        camera->stop();
    }
    if (encoder) tjDestroy(encoder);
    camera->close();
    std::fprintf(stderr, "Kinect RGB capture stopped\n");
    return 1;
}
