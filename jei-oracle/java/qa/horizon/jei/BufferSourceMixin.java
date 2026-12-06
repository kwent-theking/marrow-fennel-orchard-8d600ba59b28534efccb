package qa.horizon.jei.mixin;

import com.mojang.blaze3d.vertex.VertexConsumer;
import net.minecraft.client.renderer.MultiBufferSource;
import net.minecraft.client.renderer.RenderType;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;
import qa.horizon.jei.DrawCapture;

/**
 * Catalog export only: a batched draw that no captured call replaced (3D
 * blocks and entities, gradients, text drawn straight through a Font) keeps
 * the recipe's slot preview.
 */
@Mixin(MultiBufferSource.BufferSource.class)
abstract class BufferSourceMixin {
    @Inject(method = "getBuffer(Lnet/minecraft/client/renderer/RenderType;)Lcom/mojang/blaze3d/vertex/VertexConsumer;",
        at = @At("HEAD"), require = 0, remap = false)
    private void uncaptured(RenderType type, CallbackInfoReturnable<VertexConsumer> ci) {
        if (DrawCapture.active()) DrawCapture.uncaptured("buffer");
    }
}
