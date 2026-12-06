package qa.horizon.jei.mixin;

import com.mojang.blaze3d.vertex.BufferUploader;
import com.mojang.blaze3d.vertex.MeshData;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;
import qa.horizon.jei.DrawCapture;

/** Catalog export only: immediate textured draws (blit, blitSprite, JEI's own drawables) become ops, undrawn. */
@Mixin(BufferUploader.class)
abstract class UploaderMixin {
    @Inject(method = "drawWithShader(Lcom/mojang/blaze3d/vertex/MeshData;)V", at = @At("HEAD"),
        cancellable = true, require = 0, remap = false)
    private static void capture(MeshData mesh, CallbackInfo ci) {
        if (DrawCapture.active()) {
            try {
                DrawCapture.quads(mesh);
            } finally {
                mesh.close();
                ci.cancel();
            }
        }
    }
}
