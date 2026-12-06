package qa.horizon.jei.mixin;

import com.llamalad7.mixinextras.injector.wrapoperation.Operation;
import com.llamalad7.mixinextras.injector.wrapoperation.WrapOperation;
import com.mojang.blaze3d.vertex.PoseStack;
import com.mojang.blaze3d.vertex.VertexConsumer;
import net.minecraft.client.renderer.MultiBufferSource;
import net.minecraft.client.renderer.RenderType;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Coerce;
import qa.horizon.jei.SceneCapture;

/** The flame is the only SuperByteBuffer call of AnimatedBlazeBurner.draw. */
@Mixin(targets = "com.simibubi.create.compat.jei.category.animations.AnimatedBlazeBurner", remap = false)
abstract class BlazeFlameMixin {
    @WrapOperation(method = "draw(Lnet/minecraft/client/gui/GuiGraphics;II)V", at = @At(value = "INVOKE",
        target = "Lnet/minecraft/client/renderer/MultiBufferSource$BufferSource;getBuffer("
            + "Lnet/minecraft/client/renderer/RenderType;)Lcom/mojang/blaze3d/vertex/VertexConsumer;"))
    private VertexConsumer flameBuffer(MultiBufferSource.BufferSource source, RenderType type,
                                       Operation<VertexConsumer> original) {
        // This consumer is used only by renderInto below. During capture the original draw is skipped.
        return SceneCapture.replacesFlameDraw() ? null : original.call(source, type);
    }

    @WrapOperation(method = "draw(Lnet/minecraft/client/gui/GuiGraphics;II)V", at = @At(value = "INVOKE",
        target = "Lnet/createmod/catnip/render/SuperByteBuffer;renderInto("
            + "Lcom/mojang/blaze3d/vertex/PoseStack;Lcom/mojang/blaze3d/vertex/VertexConsumer;)V"))
    private void flame(@Coerce Object buffer, PoseStack pose, VertexConsumer consumer, Operation<Void> original) {
        if (!SceneCapture.flame(pose.last().pose())) original.call(buffer, pose, consumer);
    }
}
