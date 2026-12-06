package qa.horizon.jei.mixin;

import com.llamalad7.mixinextras.injector.wrapoperation.Operation;
import com.llamalad7.mixinextras.injector.wrapoperation.WrapOperation;
import com.mojang.blaze3d.vertex.PoseStack;
import net.minecraft.client.renderer.MultiBufferSource;
import net.minecraft.client.renderer.block.BlockRenderDispatcher;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Coerce;
import qa.horizon.jei.SceneCapture;

@Mixin(targets = "net.createmod.catnip.gui.element.GuiGameElement$GuiBlockModelRenderBuilder", remap = false)
abstract class GuiBlockModelMixin {
    @WrapOperation(method = "render(Lnet/minecraft/client/gui/GuiGraphics;)V", at = @At(value = "INVOKE",
        target = "Lnet/createmod/catnip/gui/element/GuiGameElement$GuiBlockModelRenderBuilder;renderModel("
            + "Lnet/minecraft/client/renderer/block/BlockRenderDispatcher;"
            + "Lnet/minecraft/client/renderer/MultiBufferSource$BufferSource;"
            + "Lcom/mojang/blaze3d/vertex/PoseStack;)V"))
    private void capture(@Coerce Object builder, BlockRenderDispatcher renderer,
                         MultiBufferSource.BufferSource buffer, PoseStack pose, Operation<Void> original) {
        if (!SceneCapture.intercept(builder, pose.last().pose())) original.call(builder, renderer, buffer, pose);
    }
}
