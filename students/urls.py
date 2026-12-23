from django.urls import path
from . import views

app_name = 'students'

urlpatterns = [
    # Student management
    path('', views.student_list, name='student_list'),
    path('add/', views.student_add, name='student_add'),
    path('<int:pk>/', views.student_detail, name='student_detail'),
    path('<int:pk>/edit/', views.student_update, name='student_update'),
    path('<int:pk>/delete/', views.student_delete, name='student_delete'),

    # Class management
    path('classes/', views.class_list, name='class_list'),
    path('classes/<int:pk>/', views.class_detail, name='class_detail'),
    path('class/<int:class_id>/download/', views.class_download, name='class_download'),
    path('classes/<int:pk>/download/', views.class_download, name='class_download_legacy'),
    path('class/<int:class_id>/pdf/', views.class_pdf, name='class_pdf'),
    path('promotions/', views.promotion_history, name='promotion_history'),

    # Parent management
    path('parents/', views.parent_list, name='parent_list'),
    path('add_parents/', views.add_parent, name='add_parent'),
    path('parents/<int:pk>/', views.parent_detail, name='parent_detail'),
    path('parents/<int:pk>/edit/', views.parent_update, name='parent_update'),
    path('parents/<int:pk>/delete/', views.parent_delete, name='parent_delete'),
]